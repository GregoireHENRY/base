package io.github.gregoirehenry.base;

import android.content.Context;
import android.os.Build;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

/** The phone's node, as src/base/node/client.py is a computer's: a connection kept open to the hub, which asks for
 *  the phone's files through it, and a snapshot of the phone every few seconds. Only connects out. A phone has no
 *  Claude sessions and no git: those questions get empty answers. */
final class Node implements Runnable {
    static final String TAG = "base";
    static final int SNAPSHOT_EVERY = 5; // seconds
    static final int CONNECT_TIMEOUT = 20_000, READ_TIMEOUT = 75_000; // the hub pings every 30 s
    static final String[] FEATURES = {"fs.raw.range", "share"};

    /** What the service shows of the connection, and the hub's word on sharing. Called from the node's threads. */
    interface Listener {
        void state(String state); // connecting, connected, unreachable, refused

        void told(boolean sharing);
    }

    private final Files files;
    private final String token;
    private final Listener listener;
    private final ExecutorService pool = Executors.newFixedThreadPool(3);
    private final ScheduledExecutorService timer = Executors.newSingleThreadScheduledExecutor();
    private volatile boolean running = true;
    private volatile boolean sharing = true;
    private volatile WebSocket ws;
    private volatile String lastSnap = "";
    private volatile long lastSent;
    private Thread thread;

    Node(Context ctx, String token, Listener listener) {
        this.token = token;
        this.listener = listener;
        Map<String, String> shared = new LinkedHashMap<>();
        shared.put(Prefs.NAME, Prefs.ROOT);
        files = new Files(shared, new File(ctx.getFilesDir(), "history"));
    }

    void start() {
        thread = new Thread(this, "base-node");
        thread.start();
    }

    void stop() {
        running = false;
        WebSocket w = ws;
        if (w != null) w.close();
        if (thread != null) thread.interrupt();
        timer.shutdownNow();
        pool.shutdownNow();
    }

    @Override
    public void run() {
        long delay = 1000;
        while (running) {
            long started = System.currentTimeMillis();
            ScheduledFuture<?> pusher = null;
            try {
                listener.state("connecting");
                Map<String, String> h = new LinkedHashMap<>();
                h.put("Authorization", "Bearer " + token);
                h.put("X-Base-Node", Prefs.NAME);
                h.put("User-Agent", "base-android/" + Config.VERSION);
                WebSocket w = WebSocket.connect(Prefs.hub(), h, CONNECT_TIMEOUT, READ_TIMEOUT);
                ws = w;
                Log.i(TAG, "connected to " + Prefs.hub() + " as " + Prefs.NAME);
                listener.state("connected");
                lastSnap = "";
                pusher = timer.scheduleWithFixedDelay(this::push, 0, SNAPSHOT_EVERY, TimeUnit.SECONDS);
                while (running) {
                    String msg = w.receive();
                    if (msg == null) break;
                    JSONObject req;
                    try {
                        req = new JSONObject(msg);
                    } catch (JSONException e) {
                        continue;
                    }
                    pool.execute(() -> answer(w, req));
                }
            } catch (WebSocket.Refused e) {
                Log.w(TAG, "the hub refused the node (" + e.status + "): check its token");
                listener.state(e.status == 401 ? "refused" : "unreachable");
            } catch (IOException | RuntimeException e) {
                if (running) Log.w(TAG, "hub unreachable: " + e);
                listener.state("unreachable");
            } finally {
                if (pusher != null) pusher.cancel(true);
                WebSocket w = ws;
                ws = null;
                if (w != null) w.close();
            }
            if (!running) break;
            if (System.currentTimeMillis() - started > 60_000) delay = 1000;
            Log.i(TAG, "reconnecting in " + delay / 1000 + " s");
            try {
                Thread.sleep(delay);
            } catch (InterruptedException e) {
                break;
            }
            delay = Math.min(delay * 2, 60_000);
        }
    }

    JSONObject snapshot() throws JSONException {
        return new JSONObject().put("node", Prefs.NAME).put("home", Prefs.ROOT)
                .put("host", Build.MANUFACTURER + " " + Build.MODEL).put("os", "Android " + Build.VERSION.RELEASE)
                .put("version", Config.VERSION).put("features", new JSONArray(Arrays.asList(FEATURES)))
                .put("herdr", false).put("limits", JSONObject.NULL).put("limits_at", JSONObject.NULL)
                .put("plan", JSONObject.NULL).put("plan_at", JSONObject.NULL)
                .put("roots", sharing ? files.info() : new JSONArray()).put("sharing", sharing).put("android", true)
                .put("sessions", new JSONArray());
    }

    /** The snapshot, when it changed or a minute went by. On the timer's thread: never throws (that stops it). */
    private void push() {
        WebSocket w = ws;
        if (w == null) return;
        try {
            JSONObject snap = snapshot();
            String key = snap.toString();
            long now = System.currentTimeMillis();
            if (!key.equals(lastSnap) || now - lastSent > 60_000) {
                w.send(new JSONObject().put("push", "snapshot").put("data", snap).toString());
                lastSnap = key;
                lastSent = now;
            }
        } catch (Exception e) {
            Log.w(TAG, "snapshot not sent: " + e);
            w.close(); // the reading thread sees it and connects again
        }
    }

    private void answer(WebSocket w, JSONObject req) {
        String method = req.optString("method");
        JSONObject p = req.optJSONObject("params");
        if (p == null) p = new JSONObject();
        JSONObject reply = new JSONObject();
        try {
            reply.put("id", req.opt("id"));
            try {
                reply.put("result", call(method, p));
            } catch (Files.Error e) {
                reply.put("error", new JSONObject().put("code", e.code).put("message", e.getMessage()));
            } catch (OutOfMemoryError e) {
                reply.put("error", new JSONObject().put("code", "too_big").put("message", "too large for the phone"));
            } catch (Exception e) {
                Log.w(TAG, method + " failed", e);
                reply.put("error", new JSONObject().put("code", "failed").put("message", String.valueOf(e.getMessage())));
            }
            w.send(reply.toString());
        } catch (IOException | JSONException e) {
            Log.w(TAG, "no answer sent for " + method + ": " + e);
        }
    }

    private static Long opt(JSONObject p, String key) {
        return p.has(key) && !p.isNull(key) ? p.optLong(key) : null;
    }

    private static List<String> strings(JSONArray a) {
        List<String> out = new ArrayList<>();
        for (int i = 0; a != null && i < a.length(); i++) out.add(a.optString(i));
        return out;
    }

    private Object call(String method, JSONObject p) throws Exception {
        switch (method) {
            case "ping":
                return new JSONObject().put("node", Prefs.NAME).put("time", System.currentTimeMillis() / 1000.0)
                        .put("version", Config.VERSION);
            case "node.share": // the hub's switch: as it keeps it, when it changes and at each connection
                sharing = p.optBoolean("on", true);
                lastSnap = ""; // the next snapshot goes at once
                listener.told(sharing);
                return new JSONObject().put("sharing", sharing);
            case "sessions.live":
            case "sessions.history":
                return new JSONArray();
            default:
                break;
        }
        if ((method.startsWith("fs.") || method.startsWith("git.")) && !sharing) {
            throw new Files.Error("not_sharing", Prefs.NAME + " is not sharing its files now");
        }
        String root = p.optString("root"), path = p.optString("path");
        switch (method) {
            case "fs.roots":
                return files.info();
            case "fs.list":
                return files.list(root, path, p.optBoolean("hidden"));
            case "fs.read":
                return files.read(root, path);
            case "fs.raw":
                return files.raw(root, path, opt(p, "offset"), opt(p, "length"));
            case "fs.write":
                return files.write(root, path, p.optString("text"), p.isNull("base") ? null : p.optString("base"));
            case "fs.mkdir":
                return files.mkdir(root, path);
            case "fs.move":
                return files.move(root, path, p.optString("to"));
            case "fs.delete":
                return files.delete(root, path);
            case "fs.upload":
                return files.upload(root, path, p.optString("data"), p.optBoolean("replace"));
            case "fs.latest":
                return files.latest(path, strings(p.optJSONArray("patterns")), p.optInt("limit", 24));
            case "fs.real":
                return files.real(p.optJSONArray("paths"));
            case "git.repos":
                return new JSONArray();
            default:
                throw new Files.Error("unknown", "unknown method " + method);
        }
    }
}
