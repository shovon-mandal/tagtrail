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
    // Three independent switches (default on). Pop-up = theft/urgent alerts show on top of the
    // screen (heads-up); Sound and Vibrate are separate, so "pop up but no sound, no vibration"
    // is possible. Android fixes a channel's sound/importance at creation, so the chosen
    // combination is baked into the channel id and a change makes fresh channels.
    static final String K_POPUP = "alerts_popup";
    static final String K_SOUND = "alerts_sound";
    static final String K_VIBE  = "alerts_vibrate";

    private static final long[] BUZZ = {0, 600, 250, 600, 250, 600};
    static final String CH_RUN = "tt_running";

    static boolean flag(Context ctx, String k) {           // sound is off until the owner switches it on
        return !ctx.getSharedPreferences(PREFS, MODE_PRIVATE).getString(k, k.equals(K_SOUND) ? "0" : "1").equals("0");
    }
    static String key(Context ctx) {
        return (flag(ctx, K_POPUP) ? "p1" : "p0") + (flag(ctx, K_SOUND) ? "s1" : "s0") + (flag(ctx, K_VIBE) ? "v1" : "v0");
    }
    static String chTheft(Context ctx) { return "tt_theft_" + key(ctx); }
    static String chAlert(Context ctx) { return "tt_alerts_" + key(ctx); }
    static String chInfo(Context ctx) { return "tt_info_" + key(ctx); }
    static String chBuzz(Context ctx) { return "tt_buzz_" + key(ctx); }
    static String chQuiet(Context ctx) { return "tt_quiet_" + key(ctx); }

    private static final int RUN_ID = 1;

    private volatile boolean running;
    private volatile HttpURLConnection conn;
    private Thread worker;
    private ConnectivityManager.NetworkCallback netCallback;
    private int nextId = 100;
    private volatile long lastLine = 0;
    private final java.util.LinkedHashSet<String> shown = new java.util.LinkedHashSet<>();   // ids, against repeats
    private long lateRang = 0;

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

    static void setFlags(Context ctx, boolean popup, boolean sound, boolean vibrate) {
        ctx.getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putString(K_POPUP, popup ? "1" : "0")
                .putString(K_SOUND, sound ? "1" : "0")
                .putString(K_VIBE, vibrate ? "1" : "0").apply();
        createChannels(ctx);     // fresh channels for the new combination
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
                    // only drop the socket to reconnect if it has gone quiet (saves churn, and
                    // therefore battery, on flaky networks that flip WiFi/mobile often)
                    if (System.currentTimeMillis() - lastLine > 60000) {
                        HttpURLConnection c = conn;
                        if (c != null) c.disconnect();
                    }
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
                c.setRequestProperty("Connection", "keep-alive");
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
                    lastLine = System.currentTimeMillis();
                    if (line.trim().isEmpty()) continue;
                    JSONObject m = new JSONObject(line);
                    if (!"message".equals(m.optString("event"))) continue;
                    String id = m.optString("id", "");
                    if (id.isEmpty() || shown.add(id)) show(m);
                    if (shown.size() > 200) shown.remove(shown.iterator().next());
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

        boolean popup = flag(ctx, K_POPUP), snd = flag(ctx, K_SOUND), vib = flag(ctx, K_VIBE);
        // the normal phone notification tone - never the alarm ringtone
        android.net.Uri sound = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION);
        AudioAttributes aa = new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_NOTIFICATION)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build();

        // theft/urgent: HIGH makes it pop up on top (heads-up); DEFAULT just shows it. Sound and
        // vibration are set independently, so "pop up, no sound, no vibration" works.
        NotificationChannel theft = new NotificationChannel(chTheft(ctx), "Theft and urgent alerts",
                popup ? NotificationManager.IMPORTANCE_HIGH : NotificationManager.IMPORTANCE_DEFAULT);
        theft.setDescription("Moving while parked, tracker alarms, tracker gone silent, panic");
        theft.enableVibration(vib);
        if (vib) theft.setVibrationPattern(new long[]{0, 400, 200, 400});
        theft.setSound(snd ? sound : null, snd ? aa : null);
        theft.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        nm.createNotificationChannel(theft);

        NotificationChannel alert = new NotificationChannel(chAlert(ctx), "Alerts", NotificationManager.IMPORTANCE_DEFAULT);
        alert.setDescription("Engine, places, battery and other alerts");
        alert.enableVibration(vib);
        alert.setSound(snd ? sound : null, snd ? aa : null);
        nm.createNotificationChannel(alert);

        // safety alerts the owner wants without a sound (tracker alarms, went silent, problems):
        // shown and vibrating, never a tone
        NotificationChannel quiet = new NotificationChannel(chQuiet(ctx), "Safety alerts (vibrate, no sound)",
                NotificationManager.IMPORTANCE_DEFAULT);
        quiet.setDescription("Tracker alarms, tracker gone silent, TagTrail problems - vibration only");
        quiet.setSound(null, null);
        quiet.enableVibration(vib);
        if (vib) quiet.setVibrationPattern(new long[]{0, 300, 150, 300});
        quiet.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        nm.createNotificationChannel(quiet);

        // theft alerts without a sound: on top of the screen, with a long vibration that is felt in a pocket
        NotificationChannel buzz = new NotificationChannel(chBuzz(ctx), "Theft alerts (vibrate, no sound)",
                popup ? NotificationManager.IMPORTANCE_HIGH : NotificationManager.IMPORTANCE_DEFAULT);
        buzz.setDescription("Moving while parked, engine on, riding without you - vibration only");
        buzz.setSound(null, null);
        buzz.enableVibration(vib);
        if (vib) buzz.setVibrationPattern(BUZZ);
        buzz.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        nm.createNotificationChannel(buzz);

        NotificationChannel info = new NotificationChannel(chInfo(ctx), "Reports and info", NotificationManager.IMPORTANCE_LOW);
        info.setDescription("Daily summary, weekly report, back online");
        info.setSound(null, null);
        nm.createNotificationChannel(info);

        // tidy away channels from other combinations
        for (NotificationChannel ch : nm.getNotificationChannels()) {
            String id = ch.getId();
            if ((id.startsWith("tt_theft_") || id.startsWith("tt_alerts_") || id.startsWith("tt_info_") || id.startsWith("tt_quiet_") || id.startsWith("tt_buzz_"))
                    && !id.endsWith(key(ctx))) nm.deleteNotificationChannel(id);
        }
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
                .setSmallIcon(R.drawable.ic_stat_tagtrail)
                .setColor(0xFF4F46E5)
                .setContentTitle("TagTrail is on guard")
                .setContentText("Waiting for alerts from your board")
                .setOngoing(true)
                .setContentIntent(openAlerts(0));
        if (Build.VERSION.SDK_INT < 26) b.setPriority(Notification.PRIORITY_MIN);
        return b.build();
    }

    private void show(JSONObject m) {
        String title = m.optString("title", "TagTrail");
        String msg = m.optString("message", "");
        int prio = m.optInt("priority", 3);
        boolean theft = prio >= 4;               // theft and other urgent kinds, also when sent without a sound
        boolean vibrateOnly = false;             // TagTrail marks "silent" safety alerts with this tag
        JSONArray tags = m.optJSONArray("tags");
        if (tags != null) for (int i = 0; i < tags.length(); i++) {
            if ("tt_vibrate".equals(tags.optString(i))) vibrateOnly = true;
            if ("tt_urgent".equals(tags.optString(i))) theft = true;
        }
        // Catching up after the phone was offline: a theft alert from the last 2 hours still alerts, but
        // only the first of the pile; everything else older than 10 minutes arrives without a sound.
        long now = System.currentTimeMillis(), age = now - m.optLong("time", now / 1000) * 1000;
        boolean hush = false;
        if (age > 600_000L) {
            boolean urgent = theft && age < 7_200_000L;
            hush = !urgent || now - lateRang < 60_000L;
            if (!hush) lateRang = now;
        }
        String ch = hush ? chInfo(this) : vibrateOnly ? (theft ? chBuzz(this) : chQuiet(this)) : prio >= 4 ? chTheft(this) : prio <= 2 ? chInfo(this) : chAlert(this);
        int id = nextId++;
        Notification.Builder b = builder(ch)
                .setSmallIcon(R.drawable.ic_stat_tagtrail)
                .setColor(theft ? 0xFFDC2626 : 0xFF4F46E5)
                .setCategory(theft ? Notification.CATEGORY_ALARM : Notification.CATEGORY_STATUS)
                .setContentTitle(title)
                .setContentText(msg)
                .setStyle(new Notification.BigTextStyle().bigText(msg))
                .setAutoCancel(true)
                .setShowWhen(true)
                .setWhen(m.optLong("time", System.currentTimeMillis() / 1000) * 1000)
                .setContentIntent(openAlerts(id));
        if (Build.VERSION.SDK_INT < 26) {        // channels do this on newer Android
            boolean popup = flag(this, K_POPUP);
            b.setPriority(hush ? Notification.PRIORITY_LOW : theft ? (popup ? Notification.PRIORITY_HIGH : Notification.PRIORITY_DEFAULT)
                    : vibrateOnly ? Notification.PRIORITY_DEFAULT
                    : prio <= 2 ? Notification.PRIORITY_LOW : Notification.PRIORITY_DEFAULT);
            int d = 0;
            if (flag(this, K_SOUND) && !vibrateOnly && !hush) d |= Notification.DEFAULT_SOUND;
            if (flag(this, K_VIBE) && !hush) d |= Notification.DEFAULT_VIBRATE;
            b.setDefaults(d);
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
