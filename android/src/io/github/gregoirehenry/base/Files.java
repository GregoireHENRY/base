package io.github.gregoirehenry.base;

import android.system.ErrnoException;
import android.system.Os;
import android.system.StructStat;
import android.util.Base64;
import android.webkit.MimeTypeMap;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.RandomAccessFile;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.LinkOption;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.PriorityQueue;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** The phone's shared folders, as base's Python node serves a computer's (src/base/node/files.py): the same answers,
 *  through the same checks. A path never leaves its shared folder ('..' refused, links followed and checked), the
 *  credentials (DENY) are never read, the private places (hidden entries at the top) never shown, and what a delete
 *  removes goes into base's trash, kept a month. Keep the two in step. */
final class Files {
    static final class Error extends Exception {
        final String code;

        Error(String code, String message) {
            super(message);
            this.code = code;
        }
    }

    static final String[] DENY = {
            ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".cloudflared", ".netrc", ".pgpass",
            ".git-credentials", ".password-store", "keychains", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx",
            "*.keychain", "*.keychain-db", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".env", ".env.*", "*.env",
            "secrets.*", "*.secret", "*.secrets", "credentials", "credentials.*", "*.token", "*.tokens",
            ".credentials.json", "*token", "*tokens", "auth.json", ".npmrc", ".pypirc", "*.ppk", "key4.db",
            "logins.json", "login data", "web data", "cookies", "cookies.sqlite", "node.toml", "adbkey",
    };
    static final String[] PRIVATE = {".*", "Library", "AppData", "Application Data", "Local Settings", "NTUSER*"};
    static final String[] SKIP = {".git", "node_modules", "target", "__pycache__", ".venv", "venv", ".cache"};
    static final long TEXT_MAX = 4L << 20, RAW_MAX = 40L << 20, CHUNK_MAX = 16L << 20, UPLOAD_MAX = 10L << 20;
    static final int LIST_MAX = 5000, WALK_MAX = 200_000, HISTORY_KEEP = 50, TRASH_DAYS = 30;
    static final String TRASH = ".base-trash"; // at the top of the shared folder: private, so never listed

    private static final Pattern[] DENIED = new Pattern[DENY.length];
    private static final Pattern[] PRIVATES = new Pattern[PRIVATE.length];
    private static final SecureRandom RANDOM = new SecureRandom();

    static {
        for (int i = 0; i < DENY.length; i++) DENIED[i] = fnmatch(DENY[i]);
        for (int i = 0; i < PRIVATE.length; i++) PRIVATES[i] = glob(PRIVATE[i]);
    }

    final Map<String, File> roots = new LinkedHashMap<>();
    private final File history;
    final boolean writable = true;

    Files(Map<String, String> shared, File history) {
        for (Map.Entry<String, String> e : shared.entrySet()) {
            File f = new File(e.getValue());
            try {
                f = f.getCanonicalFile();
            } catch (IOException ignored) {
                // kept as given: it may not exist yet
            }
            roots.put(e.getKey(), f);
        }
        this.history = history;
    }

    // patterns

    /** fnmatch's: '*' anything, '?' one character; the whole name, lowercase (as DENY's names). */
    private static Pattern fnmatch(String p) {
        StringBuilder r = new StringBuilder();
        for (char c : p.toCharArray()) {
            if (c == '*') r.append(".*");
            else if (c == '?') r.append('.');
            else r.append(Pattern.quote(String.valueOf(c)));
        }
        return Pattern.compile(r.toString(), Pattern.DOTALL);
    }

    /** files.py's glob: '*' and '?' stay within a folder, '**' crosses them; case-insensitive. */
    static Pattern glob(String pattern) {
        StringBuilder r = new StringBuilder();
        int i = 0;
        while (i < pattern.length()) {
            if (pattern.startsWith("**/", i)) {
                r.append("(?:.*/)?");
                i += 3;
            } else if (pattern.startsWith("**", i)) {
                r.append(".*");
                i += 2;
            } else {
                char c = pattern.charAt(i);
                if (c == '*') r.append("[^/]*");
                else if (c == '?') r.append("[^/]");
                else r.append(Pattern.quote(String.valueOf(c)));
                i += 1;
            }
        }
        return Pattern.compile(r.toString(), Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE);
    }

    boolean denied(String name) {
        String n = name.toLowerCase(Locale.ROOT);
        for (Pattern p : DENIED) if (p.matcher(n).matches()) return true;
        return false;
    }

    /** Whether a path (its parts, relative to a shared folder) is, or lies in, a private place. */
    boolean hidden(List<String> parts) {
        StringBuilder prefix = new StringBuilder();
        for (String part : parts) {
            if (prefix.length() > 0) prefix.append('/');
            prefix.append(part);
            for (Pattern p : PRIVATES) if (p.matcher(prefix).matches()) return true;
        }
        return false;
    }

    static List<String> parts(String rel) throws Error {
        List<String> out = new ArrayList<>();
        for (String p : (rel == null ? "" : rel).replace('\\', '/').split("/")) {
            if (p.isEmpty() || p.equals(".")) continue;
            if (p.equals("..")) throw new Error("forbidden", "'..' is not allowed");
            if (p.indexOf('\0') >= 0) throw new Error("forbidden", "not a name");
            out.add(p);
        }
        return out;
    }

    private static String join(List<String> parts) {
        return String.join("/", parts);
    }

    private File root(String root) throws Error {
        File base = roots.get(root);
        if (base == null) throw new Error("not_found", "no shared folder named '" + root + "'");
        return base;
    }

    private static boolean within(File base, File f) {
        String b = base.getPath(), p = f.getPath();
        return p.equals(b) || p.startsWith(b.endsWith("/") ? b : b + "/");
    }

    private static List<String> relative(File base, File f) {
        String b = base.getPath(), p = f.getPath();
        if (p.equals(b)) return new ArrayList<>();
        return new ArrayList<>(Arrays.asList(p.substring(b.length() + (b.endsWith("/") ? 0 : 1)).split("/")));
    }

    private void check(List<String> parts) throws Error {
        for (String p : parts) if (denied(p)) throw new Error("forbidden", "private path");
        if (hidden(parts)) throw new Error("forbidden", "private path");
    }

    /** A path in a shared folder, its links followed: refused when it, or where it leads, is private or outside. */
    File resolve(String root, String rel) throws Error {
        File base = root(root);
        List<String> parts = parts(rel);
        check(parts);
        File f = base;
        for (String p : parts) f = new File(f, p);
        File real;
        try {
            real = f.getCanonicalFile();
        } catch (IOException e) {
            throw new Error("forbidden", "not a path here");
        }
        if (!within(base, real)) throw new Error("forbidden", "outside the shared folder");
        check(relative(base, real));
        return real;
    }

    /** A name in its folder, the name itself (a link stays the link): what a rename, a move or a delete acts on. */
    private File entry(String root, String path) throws Error {
        List<String> parts = parts(path);
        if (parts.isEmpty()) throw new Error("forbidden", "not the shared folder itself");
        File folder = resolve(root, join(parts.subList(0, parts.size() - 1)));
        if (!folder.isDirectory()) throw new Error("not_found", "no such folder");
        String name = parts.get(parts.size() - 1);
        List<String> inner = relative(root(root), folder);
        inner.add(name);
        if (denied(name) || hidden(inner)) throw new Error("forbidden", "private path");
        return new File(folder, name);
    }

    private static boolean lexists(File f) {
        return java.nio.file.Files.exists(f.toPath(), LinkOption.NOFOLLOW_LINKS);
    }

    private static boolean isLink(File f) {
        return java.nio.file.Files.isSymbolicLink(f.toPath());
    }

    /** To the nanosecond, as a save's "changed since it was opened?" needs: java.nio's gave whole seconds on Android
     *  (in the emulator), and a second save within the same second overwrote the first without a word. */
    static long mtimeNs(File f) {
        try {
            StructStat s = Os.stat(f.getPath());
            return s.st_mtim.tv_sec * 1_000_000_000L + s.st_mtim.tv_nsec;
        } catch (ErrnoException e) {
            return f.lastModified() * 1_000_000L;
        }
    }

    static String mime(String name) {
        int dot = name.lastIndexOf('.');
        if (dot < 0) return "";
        String m = MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substring(dot + 1).toLowerCase(Locale.ROOT));
        return m == null ? "" : m;
    }

    // what the hub asks

    JSONArray info() throws JSONException {
        JSONArray out = new JSONArray();
        for (Map.Entry<String, File> e : roots.entrySet()) {
            out.put(new JSONObject().put("name", e.getKey()).put("path", e.getValue().getPath())
                    .put("exists", e.getValue().isDirectory()));
        }
        return out;
    }

    JSONObject list(String root, String path, boolean showHidden) throws Error, JSONException {
        File d = resolve(root, path);
        if (!d.isDirectory()) throw new Error("not_dir", "not a folder");
        List<String> inner = relative(root(root), d);
        File[] all = d.listFiles();
        List<JSONObject> entries = new ArrayList<>();
        boolean truncated = false;
        for (File e : all == null ? new File[0] : all) {
            String name = e.getName();
            List<String> rel = new ArrayList<>(inner);
            rel.add(name);
            if (denied(name) || (!showHidden && name.startsWith(".")) || hidden(rel)) continue;
            JSONObject x = new JSONObject().put("name", name).put("link", isLink(e));
            if (!e.exists()) {
                x.put("kind", "broken").put("size", JSONObject.NULL).put("mtime", JSONObject.NULL);
            } else {
                boolean dir = e.isDirectory();
                x.put("kind", dir ? "dir" : "file").put("size", dir ? JSONObject.NULL : (Object) e.length())
                        .put("mtime", e.lastModified() / 1000.0);
            }
            entries.add(x);
            if (entries.size() >= LIST_MAX) {
                truncated = true;
                break;
            }
        }
        entries.sort((a, b) -> {
            boolean ad = "dir".equals(a.optString("kind")), bd = "dir".equals(b.optString("kind"));
            if (ad != bd) return ad ? -1 : 1;
            return a.optString("name").toLowerCase(Locale.ROOT).compareTo(b.optString("name").toLowerCase(Locale.ROOT));
        });
        return new JSONObject().put("root", root).put("path", join(parts(path))).put("entries", new JSONArray(entries))
                .put("truncated", truncated).put("writable", writable);
    }

    static boolean isText(byte[] data) {
        for (int i = 0; i < Math.min(data.length, 8192); i++) if (data[i] == 0) return false;
        try {
            StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(data));
            return true;
        } catch (CharacterCodingException e) {
            return false;
        }
    }

    private static byte[] readAll(File f, long size) throws IOException {
        byte[] data = new byte[(int) size];
        try (InputStream in = new FileInputStream(f)) {
            int off = 0;
            while (off < data.length) {
                int n = in.read(data, off, data.length - off);
                if (n < 0) break;
                off += n;
            }
            return off == data.length ? data : Arrays.copyOf(data, off);
        }
    }

    JSONObject read(String root, String path) throws Error, JSONException, IOException {
        File p = resolve(root, path);
        if (p.isDirectory()) throw new Error("is_dir", "this is a folder");
        if (!p.exists()) throw new Error("not_found", "no such file");
        long size = p.length();
        JSONObject info = new JSONObject().put("root", root).put("path", join(parts(path))).put("name", p.getName())
                .put("size", size).put("mtime", p.lastModified() / 1000.0).put("mtime_ns", String.valueOf(mtimeNs(p)))
                .put("mime", mime(p.getName())).put("writable", writable && p.canWrite());
        if (size > TEXT_MAX) return info.put("kind", "big");
        byte[] data = readAll(p, size);
        if (isText(data)) return info.put("kind", "text").put("text", new String(data, StandardCharsets.UTF_8));
        return info.put("kind", "binary");
    }

    /** The file whole (up to RAW_MAX), or with offset the length bytes from there (up to CHUNK_MAX; 0: only what it
     *  is), through the same checks each time. */
    JSONObject raw(String root, String path, Long offset, Long length) throws Error, JSONException, IOException {
        File p = resolve(root, path);
        if (!p.isFile()) throw new Error("not_found", "no such file");
        String m = mime(p.getName());
        JSONObject info = new JSONObject().put("name", p.getName()).put("mime", m.isEmpty() ? "application/octet-stream" : m)
                .put("size", p.length()).put("mtime", p.lastModified() / 1000.0);
        if (offset == null) {
            if (p.length() > RAW_MAX) throw new Error("too_big", "larger than " + (RAW_MAX >> 20) + " MB");
            return info.put("data", Base64.encodeToString(readAll(p, p.length()), Base64.NO_WRAP));
        }
        long len = length == null ? CHUNK_MAX : length;
        if (offset < 0 || len < 0 || len > CHUNK_MAX) {
            throw new Error("bad_request", "a part is at most " + (CHUNK_MAX >> 20) + " MB, from a position in the file");
        }
        byte[] data = new byte[0];
        if (len > 0) {
            try (RandomAccessFile f = new RandomAccessFile(p, "r")) {
                long n = Math.max(0, Math.min(len, f.length() - offset));
                data = new byte[(int) n];
                f.seek(offset);
                f.readFully(data);
            }
        }
        return info.put("offset", offset).put("data", Base64.encodeToString(data, Base64.NO_WRAP));
    }

    /** Written next to it, then put in its place: a file is never half written. */
    private static void put(File p, byte[] data) throws Error {
        File tmp = new File(p.getParentFile(), "." + p.getName() + ".base-" + System.nanoTime());
        try {
            try (FileOutputStream out = new FileOutputStream(tmp)) {
                out.write(data);
                out.getFD().sync();
            }
            if (!tmp.renameTo(p)) throw new Error("failed", "could not write " + p.getName());
        } catch (IOException e) {
            throw new Error("failed", "could not write " + p.getName() + ": " + e.getMessage());
        } finally {
            //noinspection ResultOfMethodCallIgnored
            tmp.delete();
        }
    }

    JSONObject write(String root, String path, String text, String base) throws Error, JSONException {
        if (!writable) throw new Error("read_only", "this computer shares its files read-only");
        File p = resolve(root, path);
        if (p.isDirectory()) throw new Error("is_dir", "this is a folder");
        if (p.exists()) {
            if (base == null || !String.valueOf(mtimeNs(p)).equals(base)) {
                throw new Error("conflict", "the file changed since it was opened");
            }
            keep(p);
        } else {
            if (base != null) throw new Error("conflict", "the file was deleted since it was opened");
            File parent = p.getParentFile();
            if (parent == null || !parent.isDirectory()) throw new Error("not_found", "no such folder");
        }
        put(p, text.getBytes(StandardCharsets.UTF_8));
        return new JSONObject().put("mtime_ns", String.valueOf(mtimeNs(p))).put("mtime", p.lastModified() / 1000.0)
                .put("size", p.length());
    }

    JSONObject mkdir(String root, String path) throws Error, JSONException {
        if (!writable) throw new Error("read_only", "this computer shares its files read-only");
        File p = resolve(root, path);
        if (p.exists()) throw new Error("exists", "something with that name is already there");
        File parent = p.getParentFile();
        if (parent == null || !parent.isDirectory()) throw new Error("not_found", "no such folder");
        if (!p.mkdir()) throw new Error("failed", "could not make the folder");
        return new JSONObject().put("path", join(parts(path)));
    }

    private File changing(String root, String path) throws Error {
        if (!writable) throw new Error("read_only", "this computer shares its files read-only");
        File p = entry(root, path);
        if (!lexists(p)) throw new Error("not_found", "no such file or folder");
        return p;
    }

    JSONObject move(String root, String path, String to) throws Error, JSONException, IOException {
        File src = changing(root, path);
        File dst = entry(root, to);
        if (src.getCanonicalPath().equals(dst.getCanonicalPath()) && !isLink(src)) {
            if (src.getName().equals(dst.getName())) return new JSONObject().put("path", join(parts(path)));
            // the same name but its case, on a storage that ignores case: through another name
            File via = new File(src.getParentFile(), "." + src.getName() + ".base-" + System.nanoTime());
            if (!src.renameTo(via) || !via.renameTo(dst)) throw new Error("failed", "could not rename it");
            return new JSONObject().put("path", join(parts(to)));
        }
        if (lexists(dst)) throw new Error("exists", "something with that name is already there");
        if (src.isDirectory() && !isLink(src) && within(src.getCanonicalFile(), dst.getParentFile().getCanonicalFile())) {
            throw new Error("bad_request", "a folder cannot go into itself");
        }
        if (!src.renameTo(dst)) throw new Error("failed", "could not move it");
        return new JSONObject().put("path", join(parts(to)));
    }

    /** Into base's trash at the top of its shared folder, kept a month (its own from.txt says where it was). */
    JSONObject delete(String root, String path) throws Error, JSONException {
        File p = changing(root, path);
        File trash = new File(root(root), TRASH);
        String stamp = new SimpleDateFormat("yyyyMMdd-HHmmss", Locale.ROOT).format(new Date());
        File d = new File(trash, stamp + "-" + Integer.toHexString(0x10000 + RANDOM.nextInt(0xffff)).substring(1));
        if (!d.mkdirs()) throw new Error("failed", "could not make base's trash folder");
        try (FileOutputStream out = new FileOutputStream(new File(d, "from.txt"))) {
            out.write((p.getPath() + "\n").getBytes(StandardCharsets.UTF_8));
        } catch (IOException e) {
            throw new Error("failed", "could not write into base's trash");
        }
        File into = new File(d, p.getName());
        if (!p.renameTo(into)) throw new Error("failed", "could not move it into base's trash");
        long cut = System.currentTimeMillis() - TimeUnit.DAYS.toMillis(TRASH_DAYS);
        File[] old = trash.listFiles();
        for (File o : old == null ? new File[0] : old) if (o.isDirectory() && o.lastModified() < cut) erase(o);
        return new JSONObject().put("trash", into.getPath());
    }

    private static void erase(File f) {
        if (f.isDirectory() && !isLink(f)) {
            File[] in = f.listFiles();
            for (File x : in == null ? new File[0] : in) erase(x);
        }
        //noinspection ResultOfMethodCallIgnored
        f.delete();
    }

    JSONObject upload(String root, String path, String data, boolean replace) throws Error, JSONException {
        if (!writable) throw new Error("read_only", "this computer shares its files read-only");
        byte[] raw;
        try {
            raw = Base64.decode(data, Base64.DEFAULT);
        } catch (IllegalArgumentException e) {
            throw new Error("bad_request", "not base64");
        }
        if (raw.length > UPLOAD_MAX) throw new Error("too_big", "larger than " + (UPLOAD_MAX >> 20) + " MB");
        File p = resolve(root, path);
        if (p.isDirectory()) throw new Error("is_dir", "a folder has that name");
        if (p.exists()) {
            if (!replace) throw new Error("exists", "a file with that name is already there");
            keep(p);
        } else {
            File parent = p.getParentFile();
            if (parent == null || !parent.isDirectory()) throw new Error("not_found", "no such folder");
        }
        put(p, raw);
        return new JSONObject().put("path", join(parts(path))).put("size", raw.length);
    }

    /** A copy of what a save replaces, in the app's own storage (the 50 last per file). */
    private void keep(File p) {
        if (history == null) return;
        try {
            byte[] h = MessageDigest.getInstance("SHA-1").digest(p.getPath().getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder();
            for (int i = 0; i < 8; i++) hex.append(String.format(Locale.ROOT, "%02x", h[i]));
            File d = new File(history, hex.toString());
            if (!d.isDirectory() && !d.mkdirs()) return;
            try (FileOutputStream out = new FileOutputStream(new File(d, "path.txt"))) {
                out.write((p.getPath() + "\n").getBytes(StandardCharsets.UTF_8));
            }
            String stamp = new SimpleDateFormat("yyyyMMdd-HHmmss", Locale.ROOT).format(new Date())
                    + String.format(Locale.ROOT, "-%09d", System.nanoTime() % 1_000_000_000L);
            java.nio.file.Files.copy(p.toPath(), new File(d, stamp + "--" + p.getName()).toPath());
            File[] kept = d.listFiles((dir, name) -> !name.equals("path.txt"));
            if (kept != null && kept.length > HISTORY_KEEP) {
                Arrays.sort(kept, (a, b) -> a.getName().compareTo(b.getName()));
                for (int i = 0; i < kept.length - HISTORY_KEEP; i++) {
                    //noinspection ResultOfMethodCallIgnored
                    kept[i].delete();
                }
            }
        } catch (Exception ignored) {
            // a save goes on without its copy
        }
    }

    /** The (shared folder, relative path) of an absolute path, in the deepest folder holding it; null outside. */
    String[] locate(String path) {
        File real;
        try {
            real = new File(path).getCanonicalFile();
        } catch (IOException e) {
            return null;
        }
        String[] found = null;
        int depth = -1;
        for (Map.Entry<String, File> e : roots.entrySet()) {
            File base = e.getValue();
            if (within(base, real) && base.getPath().length() > depth) {
                depth = base.getPath().length();
                found = new String[] {e.getKey(), join(relative(base, real))};
            }
        }
        return found;
    }

    JSONObject real(JSONArray paths) throws JSONException {
        JSONObject out = new JSONObject();
        for (int i = 0; paths != null && i < Math.min(paths.length(), 200); i++) {
            String p = paths.optString(i);
            String[] where = locate(p);
            out.put(p, where == null ? JSONObject.NULL : new File(roots.get(where[0]), where[1]).getPath());
        }
        return out;
    }

    /** The newest files matching patterns under an absolute path, which must lie in a shared folder. */
    JSONArray latest(String path, List<String> patterns, int limit) throws Error, JSONException {
        String[] where = locate(path);
        if (where == null) throw new Error("forbidden", path + " is not in a shared folder");
        File top = resolve(where[0], where[1]);
        JSONArray out = new JSONArray();
        if (!top.isDirectory()) return out;
        List<Pattern> pats = new ArrayList<>();
        for (String p : patterns) pats.add(glob(p));
        File base = root(where[0]);
        PriorityQueue<Object[]> best = new PriorityQueue<>((a, b) -> Long.compare((long) a[0], (long) b[0]));
        List<File> todo = new ArrayList<>();
        todo.add(top);
        int seen = 0;
        while (!todo.isEmpty() && seen <= WALK_MAX) {
            File dir = todo.remove(todo.size() - 1);
            File[] in = dir.listFiles();
            for (File f : in == null ? new File[0] : in) {
                String name = f.getName();
                if (name.startsWith(".") || denied(name)) continue;
                if (f.isDirectory()) {
                    List<String> rel = relative(base, f);
                    if (!isLink(f) && !Arrays.asList(SKIP).contains(name) && !hidden(rel)) todo.add(f);
                    continue;
                }
                if (++seen > WALK_MAX) break;
                String rel = join(relative(top, f));
                boolean match = false;
                for (Pattern p : pats) match |= p.matcher(rel).matches();
                if (!match) continue;
                best.add(new Object[] {f.lastModified(), rel, f.length()});
                if (best.size() > limit) best.poll();
            }
        }
        List<Object[]> sorted = new ArrayList<>(best);
        sorted.sort((a, b) -> Long.compare((long) b[0], (long) a[0]));
        String prefix = join(parts(where[1]));
        for (Object[] x : sorted) {
            String rel = (String) x[1];
            out.put(new JSONObject().put("root", where[0]).put("path", prefix.isEmpty() ? rel : prefix + "/" + rel)
                    .put("name", rel.substring(rel.lastIndexOf('/') + 1)).put("rel", rel)
                    .put("mtime", (long) x[0] / 1000.0).put("size", x[2]).put("mime", mime(rel)));
        }
        return out;
    }
}
