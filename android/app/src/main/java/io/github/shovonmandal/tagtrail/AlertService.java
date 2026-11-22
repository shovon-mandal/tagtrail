package io.github.shovonmandal.tagtrail;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.media.AudioAttributes;
import android.media.RingtoneManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.os.Build;
import android.os.IBinder;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

/**
 * TagTrail's own phone alerts.
 *
 * Keeps one connection open to the board's ntfy server (deploy/ntfy.sh) and shows every
 * alert as a TagTrail notification - no other app needed. ntfy sends a keepalive every
 * 45 s; a dropped connection is reopened with a short back-off, and "since=<last id>"
 * fetches whatever was sent while the phone was offline (the server keeps 48 h).
 *
 * Runs as a foreground service (Android requires the small "TagTrail is listening"
 * notification for that), restarts after a reboot (BootReceiver).
 */
public class AlertService extends Service {

    static final String PREFS = "tagtrail";
    static final String K_ON = "alerts_on";
    static final String K_SERVER = "alerts_server";
    static final String K_TOPIC = "alerts_topic";
    static final String K_TOKEN = "alerts_token";
    static final String K_SINCE = "alerts_since";
    static final String K_STATE = "alerts_state";     // what the Settings page shows

    static final String CH_RUN = "tt_running";
    static final String CH_THEFT = "tt_theft";
    static final String CH_ALERT = "tt_alerts";
    static final String CH_INFO = "tt_info";

    private static final int RUN_ID = 1;

    private volatile boolean running;
    private volatile HttpURLConnection conn;
    private Thread worker;
    private ConnectivityManager.NetworkCallback netCallback;
    private int nextId = 100;

    // ------------------------------------------------------------------ start / stop
    static boolean enabled(Context ctx) {
        SharedPreferences p = ctx.getSharedPreferences(PREFS, MODE_PRIVATE);
        return p.getBoolean(K_ON, false) && !p.getString(K_SERVER, "").isEmpty();
    }

    static void start(Context ctx) {
        if (!enabled(ctx)) return;
        Intent i = new Intent(ctx, AlertService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i);
            else ctx.startService(i);
        } catch (Exception e) {
            setState(ctx, "Could not start: " + e.getMessage());
        }
    }

    static void stop(Context ctx) {
        ctx.stopService(new Intent(ctx, AlertService.class));
    }

    static void setState(Context ctx, String s) {
        ctx.getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(K_STATE, s).apply();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createChannels(this);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        Notification n = runningNotification();
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(RUN_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING);
            } else {
                startForeground(RUN_ID, n);
            }
        } catch (Exception e) {
            setState(this, "Android did not allow it to run: " + e.getMessage());
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!enabled(this)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!running) {
            running = true;
            worker = new Thread(this::loop, "tagtrail-alerts");
            worker.start();
            watchNetwork();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        HttpURLConnection c = conn;
        if (c != null) c.disconnect();
        if (worker != null) worker.interrupt();
        if (netCallback != null) {
            try {
                ((ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE)).unregisterNetworkCallback(netCallback);
            } catch (Exception ignored) {
            }
        }
        setState(this, "Off");
        super.onDestroy();
    }

    /** A new network (WiFi <-> mobile): drop the old connection at once instead of waiting. */
    private void watchNetwork() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            netCallback = new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    HttpURLConnection c = conn;
                    if (c != null) c.disconnect();
                }
            };
            cm.registerDefaultNetworkCallback(netCallback);
        } catch (Exception ignored) {
        }
    }

    // ------------------------------------------------------------------ the connection
    private void loop() {
        long backoff = 2000;
        while (running) {
            SharedPreferences p = getSharedPreferences(PREFS, MODE_PRIVATE);
            String server = p.getString(K_SERVER, ""), topic = p.getString(K_TOPIC, ""), token = p.getString(K_TOKEN, "");
            String since = p.getString(K_SINCE, "");
            try {
                String q = since.isEmpty() ? "10m" : URLEncoder.encode(since, "UTF-8");
                URL url = new URL(server.replaceAll("/+$", "") + "/" + topic + "/json?since=" + q);
                HttpURLConnection c = (HttpURLConnection) url.openConnection();
                conn = c;
                c.setConnectTimeout(15000);
                c.setReadTimeout(100000);           // ntfy sends a keepalive every 45 s
                if (!token.isEmpty()) c.setRequestProperty("Authorization", "Bearer " + token);
                int code = c.getResponseCode();
                if (code == 401 || code == 403) {
                    setState(this, "Login refused (HTTP " + code + ") - switch it off and on again in Settings");
                    sleep(300000);
                    continue;
                }
                if (code != 200) throw new Exception("HTTP " + code);
                setState(this, "Connected");
                backoff = 2000;
                BufferedReader in = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8));
                String line;
                while (running && (line = in.readLine()) != null) {
                    if (line.trim().isEmpty()) continue;
                    JSONObject m = new JSONObject(line);
                    if (!"message".equals(m.optString("event"))) continue;
                    show(m);
                    String id = m.optString("id", "");
                    if (!id.isEmpty()) p.edit().putString(K_SINCE, id).apply();
                }
                c.disconnect();
            } catch (Exception e) {
                if (!running) break;
                setState(this, "Reconnecting (" + e.getClass().getSimpleName() + ")");
            }
            sleep(backoff);
            backoff = Math.min(backoff * 2, 60000);
        }
    }

    private void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {
        }
    }

    // ------------------------------------------------------------------ notifications
    static void createChannels(Context ctx) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        NotificationChannel run = new NotificationChannel(CH_RUN, "Listening for alerts", NotificationManager.IMPORTANCE_MIN);
        run.setDescription("The small notification Android needs while TagTrail waits for alerts");
        run.setShowBadge(false);
        nm.createNotificationChannel(run);

        NotificationChannel theft = new NotificationChannel(CH_THEFT, "Theft and urgent alerts", NotificationManager.IMPORTANCE_HIGH);
        theft.setDescription("Moving while parked, tracker alarms, tracker gone silent, panic");
        theft.enableVibration(true);
        theft.setVibrationPattern(new long[]{0, 600, 250, 600, 250, 900});
        theft.setSound(RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM),
                new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build());
        theft.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        nm.createNotificationChannel(theft);

        NotificationChannel alert = new NotificationChannel(CH_ALERT, "Alerts", NotificationManager.IMPORTANCE_DEFAULT);
        alert.setDescription("Engine, places, battery and other alerts");
        nm.createNotificationChannel(alert);

        NotificationChannel info = new NotificationChannel(CH_INFO, "Reports and info", NotificationManager.IMPORTANCE_LOW);
        info.setDescription("Daily summary, weekly report, back online");
        nm.createNotificationChannel(info);
    }

    private Notification.Builder builder(String channel) {
        return Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, channel) : new Notification.Builder(this);
    }

    private PendingIntent openAlerts(int req) {
        Intent open = new Intent(Intent.ACTION_VIEW, Uri.parse("tagtrail://alerts"), this, MainActivity.class);
        open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return PendingIntent.getActivity(this, req, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    private Notification runningNotification() {
        Notification.Builder b = builder(CH_RUN)
                .setSmallIcon(android.R.drawable.ic_lock_idle_lock)
                .setContentTitle("TagTrail is watching")
                .setContentText("Alerts arrive here, straight from your board")
                .setOngoing(true)
                .setContentIntent(openAlerts(0));
        if (Build.VERSION.SDK_INT < 26) b.setPriority(Notification.PRIORITY_MIN);
        return b.build();
    }

    private void show(JSONObject m) {
        String title = m.optString("title", "TagTrail");
        String msg = m.optString("message", "");
        int prio = m.optInt("priority", 3);
        String ch = prio >= 4 ? CH_THEFT : prio <= 2 ? CH_INFO : CH_ALERT;
        int id = nextId++;
        Notification.Builder b = builder(ch)
                .setSmallIcon(prio >= 4 ? android.R.drawable.ic_dialog_alert : android.R.drawable.ic_dialog_info)
                .setContentTitle(title)
                .setContentText(msg)
                .setStyle(new Notification.BigTextStyle().bigText(msg))
                .setAutoCancel(true)
                .setShowWhen(true)
                .setWhen(m.optLong("time", System.currentTimeMillis() / 1000) * 1000)
                .setContentIntent(openAlerts(id));
        if (prio >= 5) b.setCategory(Notification.CATEGORY_ALARM);
        if (Build.VERSION.SDK_INT < 26) {
            b.setPriority(prio >= 4 ? Notification.PRIORITY_MAX : prio <= 2 ? Notification.PRIORITY_LOW : Notification.PRIORITY_DEFAULT);
            if (prio >= 4) b.setDefaults(Notification.DEFAULT_ALL);
        }
        // "Open map" button (sent by TagTrail as an ntfy view action)
        JSONArray actions = m.optJSONArray("actions");
        if (actions != null) {
            for (int i = 0; i < actions.length() && i < 2; i++) {
                JSONObject a = actions.optJSONObject(i);
                if (a == null || !"view".equals(a.optString("action"))) continue;
                String url = a.optString("url", "");
                if (url.isEmpty()) continue;
                Intent view = new Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                PendingIntent pi = PendingIntent.getActivity(this, id * 10 + i + 1, view,
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
                b.addAction(new Notification.Action.Builder(null, a.optString("label", "Open"), pi).build());
            }
        }
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        try {
            nm.notify(id, b.build());
        } catch (SecurityException e) {
            setState(this, "Notifications are blocked for TagTrail in Android settings");
        }
    }
}
