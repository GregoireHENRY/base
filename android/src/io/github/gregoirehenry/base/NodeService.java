package io.github.gregoirehenry.base;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.IBinder;
import android.os.PowerManager;

/** The phone sharing its files: the node, kept running and awake while sharing is on (its notification says how it
 *  stands), started again by Android if it stops it, and with the phone (BootReceiver). Off, nothing runs. */
public class NodeService extends Service implements Node.Listener {
    static final String CHANNEL = "node";
    static final int ID = 1;

    private Node node;
    private PowerManager.WakeLock wake;

    @Override
    public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "Sharing this phone's files",
                NotificationManager.IMPORTANCE_LOW));
        startForeground(ID, notification("Connecting to base…"), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        String token = Prefs.token(this);
        if (token.isEmpty()) {
            stopSelf();
            return;
        }
        // awake while sharing: a phone asleep is a phone the hub cannot reach (the choice is: sharing, or a viewer only)
        wake = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "base:node");
        wake.setReferenceCounted(false);
        wake.acquire();
        node = new Node(this, token, this);
        node.start();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        if (node != null) node.stop();
        if (wake != null && wake.isHeld()) wake.release();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void state(String state) {
        String text;
        switch (state) {
            case "connected":
                text = "Sharing this phone's files with base";
                Prefs.refused(this, false);
                break;
            case "refused":
                text = "base refused this phone's token: turn sharing on again in the app to give a new one";
                Prefs.refused(this, true);
                break;
            case "connecting":
                text = "Connecting to base…";
                break;
            default:
                text = "base is unreachable: trying again";
        }
        getSystemService(NotificationManager.class).notify(ID, notification(text));
    }

    @Override
    public void told(boolean sharing) {
        if (!sharing) { // turned off on the site: a viewer only, nothing left running
            Prefs.sharing(this, false);
            stopSelf();
        }
    }

    private Notification notification(String text) {
        Intent open = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.ic_notify).setContentTitle("base")
                .setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text)).setContentIntent(pi)
                .setOngoing(true).setShowWhen(false).setCategory(Notification.CATEGORY_SERVICE).build();
    }
}
