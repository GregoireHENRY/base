package io.github.gregoirehenry.base;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.ClipData;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.Toast;
import android.window.OnBackInvokedDispatcher;

import java.net.URLDecoder;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** base full screen (the site, logged in once in this app), and the switch between sharing the phone's files and
 *  being a viewer only, which the site shows in its top bar when it runs here (window.BaseApp). */
public class MainActivity extends Activity {
    private static final int FILES = 1, NOTIFY = 2;
    private static final Pattern FILENAME = Pattern.compile("filename\\*=UTF-8''([^;]+)", Pattern.CASE_INSENSITIVE);

    private FrameLayout root;
    private WebView web;
    private ValueCallback<Uri[]> picking;
    private boolean waitingForFiles; // sharing asked: back from Android's settings, once all files are allowed

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.head));
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.page));
        root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);
        // the whole screen is the app's (Android 15): the page between the system's bars, and above the keyboard
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            Insets ime = insets.getInsets(WindowInsets.Type.ime());
            FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) web.getLayoutParams();
            lp.setMargins(bars.left, bars.top, bars.right, Math.max(bars.bottom, ime.bottom));
            web.setLayoutParams(lp);
            return WindowInsets.CONSUMED;
        });

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setUserAgentString(s.getUserAgentString() + " base-app/" + Config.VERSION);
        CookieManager.getInstance().setAcceptCookie(true);
        web.addJavascriptInterface(new Bridge(), "BaseApp");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                if (ours(r.getUrl())) return false;
                try { // another site: in the phone's browser
                    startActivity(new Intent(Intent.ACTION_VIEW, r.getUrl()));
                } catch (Exception ignored) {
                    // nothing opens it
                }
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (picking != null) picking.onReceiveValue(null);
                picking = callback;
                Intent i = params.createIntent();
                if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                try {
                    startActivityForResult(i, FILES);
                } catch (Exception e) {
                    picking = null;
                    return false;
                }
                return true;
            }
        });
        web.setDownloadListener((url, ua, disposition, mime, length) -> download(url, ua, disposition, mime));
        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::back);
        }
        if (state != null) web.restoreState(state);
        else web.loadUrl(Config.SITE + "/");

        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, NOTIFY); // sharing's notification
        }
        if (Prefs.sharing(this) && !Prefs.token(this).isEmpty()) { // on, but stopped (Android, an update): again
            startForegroundService(new Intent(this, NodeService.class));
        }
    }

    private void back() {
        if (web.canGoBack()) web.goBack();
        else moveTaskToBack(true);
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() { // before Android 13
        back();
    }

    private static boolean ours(Uri u) {
        String scheme = u.getScheme();
        if ("about".equals(scheme) || "blob".equals(scheme) || "data".equals(scheme)) return true;
        Uri site = Uri.parse(Config.SITE);
        return site.getScheme().equals(scheme) && site.getEncodedAuthority().equals(u.getEncodedAuthority());
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
        if (waitingForFiles && Environment.isExternalStorageManager()) {
            waitingForFiles = false;
            setSharing(true);
        }
    }

    @Override
    protected void onPause() {
        web.onPause(); // the page's timers rest while the app is not in view
        super.onPause();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == FILES && picking != null) {
            Uri[] got = null;
            if (result == RESULT_OK && data != null) {
                ClipData clip = data.getClipData();
                if (clip != null) {
                    got = new Uri[clip.getItemCount()];
                    for (int i = 0; i < got.length; i++) got[i] = clip.getItemAt(i).getUri();
                } else if (data.getData() != null) {
                    got = new Uri[] {data.getData()};
                }
            }
            picking.onReceiveValue(got);
            picking = null;
            return;
        }
        super.onActivityResult(request, result, data);
    }

    /** A file from base, into the phone's Downloads, with this app's login (the site's links say download). */
    private void download(String url, String ua, String disposition, String mime) {
        try {
            String name = null;
            Matcher m = FILENAME.matcher(disposition == null ? "" : disposition);
            if (m.find()) name = URLDecoder.decode(m.group(1).trim(), "UTF-8");
            if (name == null || name.isEmpty() || name.contains("/")) name = URLUtil.guessFileName(url, disposition, mime);
            DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
            String cookies = CookieManager.getInstance().getCookie(url);
            if (cookies != null) r.addRequestHeader("Cookie", cookies);
            r.addRequestHeader("User-Agent", ua);
            r.setTitle(name);
            r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
            getSystemService(DownloadManager.class).enqueue(r);
            Toast.makeText(this, "Downloading " + name, Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, "Could not download it: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    /** On: the token first (once), Android's permission to all files, then the service; off: nothing runs. */
    void setSharing(boolean on) {
        if (!on) {
            Prefs.sharing(this, false);
            stopService(new Intent(this, NodeService.class));
            return;
        }
        if (Prefs.token(this).isEmpty() || Prefs.refused(this)) {
            askToken();
            return;
        }
        if (!Environment.isExternalStorageManager()) {
            new AlertDialog.Builder(this).setTitle("The phone's files")
                    .setMessage("To share them, base needs Android's permission to all files. On the next screen, turn "
                            + "on \"Allow access to manage all files\" for base, then come back.")
                    .setPositiveButton("Continue", (d, w) -> {
                        waitingForFiles = true;
                        startActivity(new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                                Uri.parse("package:" + getPackageName())));
                    })
                    .setNegativeButton("Cancel", null).show();
            return;
        }
        PowerManager pm = getSystemService(PowerManager.class);
        if (!pm.isIgnoringBatteryOptimizations(getPackageName())) { // else Android stops it when the phone sleeps
            try {
                startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        Uri.parse("package:" + getPackageName())));
            } catch (Exception ignored) {
                // that phone has no such screen
            }
        }
        Prefs.sharing(this, true);
        startForegroundService(new Intent(this, NodeService.class));
        Toast.makeText(this, "Sharing this phone's files", Toast.LENGTH_SHORT).show();
    }

    private void askToken() {
        EditText t = new EditText(this);
        t.setSingleLine(true); // before the input type: after it, its own transformation showed the token in clear
        t.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        t.setHint("node-…");
        FrameLayout box = new FrameLayout(this);
        int pad = Math.round(20 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, 0, pad, 0);
        box.addView(t);
        new AlertDialog.Builder(this).setTitle(Prefs.refused(this) ? "A new token for this phone" : "This phone's token")
                .setMessage("In base: Activity → Computers → name \"phone\" → Add a computer → Copy the token, then "
                        + "paste it here. It stays in this app.")
                .setView(box)
                .setPositiveButton("Save", (d, w) -> {
                    String v = t.getText().toString().trim();
                    if (!v.startsWith("node-")) {
                        Toast.makeText(this, "Not a node token: they start with node-", Toast.LENGTH_LONG).show();
                        return;
                    }
                    Prefs.token(this, v);
                    Prefs.refused(this, false);
                    stopService(new Intent(this, NodeService.class)); // a service still on the old token
                    setSharing(true);
                })
                .setNegativeButton("Cancel", null).show();
    }

    /** The system's bars in the page's top bar colour, their icons dark on a light one. */
    private void setBars(String color) {
        int c;
        try {
            c = Color.parseColor(color.trim());
        } catch (IllegalArgumentException e) {
            return;
        }
        root.setBackgroundColor(c);
        boolean light = (0.299 * Color.red(c) + 0.587 * Color.green(c) + 0.114 * Color.blue(c)) > 150;
        WindowInsetsController w = getWindow().getInsetsController();
        if (w != null) {
            int both = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
            w.setSystemBarsAppearance(light ? both : 0, both);
        }
    }

    /** What the page may ask of the app (only base's own page: no other site loads here). */
    final class Bridge {
        @JavascriptInterface
        public boolean sharing() {
            return Prefs.sharing(MainActivity.this);
        }

        @JavascriptInterface
        public void share(boolean on) {
            runOnUiThread(() -> {
                String url = web.getUrl();
                if (url != null && ours(Uri.parse(url))) setSharing(on);
            });
        }

        @JavascriptInterface
        public void bars(String color) {
            runOnUiThread(() -> setBars(color));
        }

        @JavascriptInterface
        public String version() {
            return Config.VERSION;
        }

        @JavascriptInterface
        public String node() {
            return Prefs.NAME;
        }
    }
}
