package io.github.gregoirehenry.base;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** The phone started: sharing again, if it was on. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        if (Intent.ACTION_BOOT_COMPLETED.equals(i.getAction()) && Prefs.sharing(c) && !Prefs.token(c).isEmpty()) {
            c.startForegroundService(new Intent(c, NodeService.class));
        }
    }
}
