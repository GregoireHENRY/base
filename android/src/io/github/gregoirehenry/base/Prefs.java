package io.github.gregoirehenry.base;

import android.content.Context;
import android.content.SharedPreferences;

/** What the app keeps, in its own private storage (never backed up): whether the phone shares its files, and the
 *  node's token, typed once by its owner (it never passes through a chat or the page). */
final class Prefs {
    static final String NAME = "phone"; // the node's name on the hub (the token says it too)
    static final String ROOT = "/storage/emulated/0"; // what is shared: the phone's storage

    private Prefs() {}

    private static SharedPreferences of(Context c) {
        return c.getSharedPreferences("base", Context.MODE_PRIVATE);
    }

    static boolean sharing(Context c) {
        return of(c).getBoolean("sharing", false);
    }

    static void sharing(Context c, boolean on) {
        of(c).edit().putBoolean("sharing", on).apply();
    }

    static String token(Context c) {
        return of(c).getString("token", "");
    }

    static void token(Context c, String token) {
        of(c).edit().putString("token", token).apply();
    }

    /** The hub refused the token (401): the next time sharing is turned on, the app asks for a new one. */
    static boolean refused(Context c) {
        return of(c).getBoolean("refused", false);
    }

    static void refused(Context c, boolean refused) {
        of(c).edit().putBoolean("refused", refused).apply();
    }

    /** The hub's address for nodes, from the site's: https://base.example.com -> wss://base.example.com/node (a test
     *  build may name another). */
    static String hub() {
        if (!Config.HUB.isEmpty()) return Config.HUB;
        String s = Config.SITE.replaceAll("/+$", "");
        return (s.startsWith("https://") ? "wss://" + s.substring(8) : "ws://" + s.replaceFirst("^http://", "")) + "/node";
    }
}
