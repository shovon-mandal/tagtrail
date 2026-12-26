package io.github.shovonmandal.tagtrail;

import android.app.AlarmManager;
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
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * TagTrail's own phone alerts - no other app needed.
 *
 * Keeps a connection open to every place the board may send an alert to: the board's own ntfy
 * server (deploy/ntfy.sh) and the ntfy.sh topic that is its backup, or ntfy.sh alone when the
 * board has no server of its own. The board lists them in /api/notify/app. ntfy sends a
 * keepalive every 45 s; a dropped connection is reopened with a short back-off, and
 * "since=<last id>" fetches whatever was sent while the phone was offline (the board keeps
 * 48 h, ntfy.sh 12 h).
 *
 * Runs as a foreground service (Android requires the small "TagTrail is on guard"
 * notification for that). BootReceiver starts it after a reboot and looks in every 15 minutes,
 * in case the phone stopped it or a connection died while the phone slept.
 */
public class AlertService extends Service {

    static final String PREFS = "tagtrail";
    static final String K_ON = "alerts_on";
    static final String K_SERVER = "alerts_server";
    static final String K_TOPIC = "alerts_topic";
    static final String K_TOKEN = "alerts_token";
    static final String K_SINCE = "alerts_since";
    static final String K_SOURCES = "alerts_sources"; // JSON list of {server, topic, token}: board first, then backup
    static final String K_CHECKED = "alerts_checked"; // when the board was last asked for that list
    static final String K_STATE = "alerts_state";     // what the Settings page shows
    // Three independent switches (default on). Pop-up = every alert that reaches the phone shows on
    // top of the screen (heads-up), reports and late ones excepted; Sound and Vibrate are separate, so "pop up but no sound, no vibration"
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
        return (flag(ctx, K_POPUP) ? "p1" : "p0") + (flag(ctx, K_SOUND) ? "s1" : "s0") + (flag(ctx, K_VIBE) ? "v1" : "v0") + "_2";     // _2: Android never lets an app raise an old channel to a pop-up
    }
    static String chTheft(Context ctx) { return "tt_theft_" + key(ctx); }
    static String chAlert(Context ctx) { return "tt_alerts_" + key(ctx); }
    static String chInfo(Context ctx) { return "tt_info_" + key(ctx); }
    static String chBuzz(Context ctx) { return "tt_buzz_" + key(ctx); }
    static String chQuiet(Context ctx) { return "tt_quiet_" + key(ctx); }

    private static final int RUN_ID = 1;
    private static final int GUARD_ID = 2;

    private static final long CHECK_MS = 15 * 60_000L;          // BootReceiver looks in this often
    private static final long REFRESH_MS = 6 * 3600_000L;       // ask the board for its addresses again

    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static volatile AlertService self;                  // the running service, if any

    private final List<Listener> listeners = new CopyOnWriteArrayList<>();
    private ConnectivityManager.NetworkCallback netCallback;
    private PowerManager.WakeLock wake;
    private int nextId = 100;
    private final LinkedHashSet<String> shown = new LinkedHashSet<>();          // ids, against repeats
    private final LinkedHashMap<String, Object[]> texts = new LinkedHashMap<>();  // text -> {time, listener}
    private long lateRang = 0;

    // ------------------------------------------------------------------ start / stop
    static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    /** Where to listen. An app updated from 1.10 or older only has the single address saved. */
    static JSONArray sources(Context ctx) {
        SharedPreferences p = prefs(ctx);
        try {
            String list = p.getString(K_SOURCES, "");
            if (!list.isEmpty()) return new JSONArray(list);
            JSONArray one = new JSONArray();
            if (!p.getString(K_SERVER, "").isEmpty()) {
                one.put(new JSONObject().put("server", p.getString(K_SERVER, ""))
                        .put("topic", p.getString(K_TOPIC, "")).put("token", p.getString(K_TOKEN, "")));
            }
            return one;
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    static boolean enabled(Context ctx) {
        return prefs(ctx).getBoolean(K_ON, false) && sources(ctx).length() > 0;
    }

    static void start(Context ctx) {
        start(ctx, false);
    }

    private static void start(Context ctx, boolean reload) {
        if (!enabled(ctx)) return;
        AlertService s = self;
        if (s != null) {          // already running: Android may refuse a second start from the background
            MAIN.post(() -> { if (self == s) s.look(reload); });
            return;
        }
        Intent i = new Intent(ctx, AlertService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i);
            else ctx.startService(i);
        } catch (Exception e) {
            setState(ctx, "Could not start: " + e.getMessage());
        }
    }

    /**
     * Ask the board where it sends alerts, save it and listen there. Returns "" when fine, else
     * what went wrong (the addresses already saved stay in use). Not on the main thread.
     */
    static String fetchSources(Context ctx) {
        SharedPreferences p = prefs(ctx);
        try {
            String base = p.getString(MainActivity.KEY_URL, "").replaceAll("/+$", "");
            HttpURLConnection c = (HttpURLConnection) new URL(base + "/api/notify/app").openConnection();
            c.setConnectTimeout(10000);
            c.setReadTimeout(15000);
            String auth = MainActivity.authHeader(p);
            if (auth != null) c.setRequestProperty("Authorization", auth);
            int code = c.getResponseCode();
            InputStream is = code < 400 ? c.getInputStream() : c.getErrorStream();
            StringBuilder sb = new StringBuilder();
            if (is != null) {
                BufferedReader r = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8));
                String line;
                while ((line = r.readLine()) != null) sb.append(line);
            }
            c.disconnect();
            if (code == 401) return "the board wants its password - open TagTrail once";
            JSONObject j = new JSONObject(sb.length() > 0 ? sb.toString() : "{}");
            if (code != 200 || !j.optBoolean("ok")) return j.optString("error", "HTTP " + code);
            JSONArray list = j.optJSONArray("sources");
            if (list == null) {                 // a board that has not updated yet
                list = new JSONArray().put(new JSONObject().put("server", j.getString("server"))
                        .put("topic", j.getString("topic")).put("token", j.optString("token", "")));
            }
            if (list.length() == 0) return "the board has no alert address yet";
            boolean changed = !list.toString().equals(sources(ctx).toString());
            p.edit().putString(K_SOURCES, list.toString()).putLong(K_CHECKED, System.currentTimeMillis()).apply();
            if (changed) start(ctx, true);
            return "";
        } catch (Exception e) {
            String m = e.getMessage();
            return m == null ? e.getClass().getSimpleName() : m;
        }
    }

    /** The next look-in by BootReceiver, also while the phone sleeps. */
    static void scheduleCheck(Context ctx) {
        AlarmManager am = (AlarmManager) ctx.getSystemService(ALARM_SERVICE);
        if (am == null) return;
        PendingIntent pi = PendingIntent.getBroadcast(ctx, 0,
                new Intent(ctx, BootReceiver.class).setAction(BootReceiver.CHECK),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        am.cancel(pi);
        if (enabled(ctx)) am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP,
                SystemClock.elapsedRealtime() + CHECK_MS, pi);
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
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        if (pm != null) {
            wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "TagTrail:alert");
            wake.setReferenceCounted(false);
        }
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
        self = this;
        scheduleCheck(this);
        look(false);
        return START_STICKY;
    }

    /** Make sure it listens at every address, and that no connection is dead. Main thread. */
    private void look(boolean reload) {
        if (listeners.isEmpty() || reload) {
            listen();
        } else {
            for (Listener l : listeners) l.kickIfQuiet(120_000);     // a connection that died in its sleep
        }
        if (netCallback == null) watchNetwork();
        if (System.currentTimeMillis() - prefs(this).getLong(K_CHECKED, 0) > REFRESH_MS) {
            new Thread(() -> fetchSources(getApplicationContext()), "tagtrail-sources").start();
        }
    }

    @Override
    public void onDestroy() {
        self = null;
        for (Listener l : listeners) l.end();
        listeners.clear();
        if (netCallback != null) {
            try {
                ((ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE)).unregisterNetworkCallback(netCallback);
            } catch (Exception ignored) {
            }
        }
        setState(this, "Off");
        super.onDestroy();
    }

    /** One listener per address, replacing the ones that run now. */
    private void listen() {
        for (Listener l : listeners) l.end();
        listeners.clear();
        JSONArray list = sources(this);
        for (int i = 0; i < list.length(); i++) {
            JSONObject o = list.optJSONObject(i);
            if (o != null && !o.optString("server").isEmpty()) listeners.add(new Listener(o, i == 0));
        }
        for (Listener l : listeners) l.start();
    }

    /** A new network (WiFi <-> mobile): reconnect at once instead of waiting. */
    private void watchNetwork() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            netCallback = new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    // only drop a socket if it has gone quiet (saves churn, and therefore
                    // battery, on flaky networks that flip WiFi/mobile often)
                    MAIN.post(() -> { for (Listener l : listeners) l.kickIfQuiet(60_000); });
                }
            };
            cm.registerDefaultNetworkCallback(netCallback);
        } catch (Exception ignored) {
        }
    }

    // ------------------------------------------------------------------ the connections
    /** What Settings shows: "Connected" only when every address is. */
    private void publishState() {
        StringBuilder sb = new StringBuilder();
        boolean all = true;
        for (Listener l : listeners) {
            all &= "Connected".equals(l.state);
            sb.append(sb.length() > 0 ? ", " : "").append(l.first ? "main: " : "backup: ").append(l.state);
        }
        setState(this, all ? "Connected" : sb.toString());
    }

    private class Listener extends Thread {
        final String server, topic, token, sinceKey;
        final boolean first;
        volatile String state = "Connecting";
        private volatile boolean ended, waiting;
        private volatile HttpURLConnection conn;
        private volatile long lastLine = System.currentTimeMillis();

        Listener(JSONObject o, boolean first) {
            super("tagtrail-alerts");
            this.first = first;
            server = o.optString("server").replaceAll("/+$", "");
            topic = o.optString("topic");
            token = o.optString("token");
            sinceKey = K_SINCE + "_" + server + "/" + topic;
        }

        void end() {
            ended = true;
            kick();
            interrupt();
        }

        /** Reconnect now: drop the socket, or cut the pause between two tries short. */
        void kick() {
            HttpURLConnection c = conn;
            if (c != null) new Thread(c::disconnect).start();      // closes a socket: never on the main thread
            if (waiting) interrupt();
        }

        void kickIfQuiet(long ms) {
            if (waiting || System.currentTimeMillis() - lastLine > ms) kick();
        }

        private void state(String s) {
            if (ended) return;
            state = s;
            publishState();
        }

        private void pause(long ms) {
            waiting = true;
            try {
                if (!ended) Thread.sleep(ms);
            } catch (InterruptedException ignored) {
            }
            waiting = false;
        }

        @Override
        public void run() {
            SharedPreferences p = prefs(AlertService.this);
            // the address used by app 1.10 and older kept its place under the plain key
            if (p.getString(sinceKey, "").isEmpty()) {
                boolean old = server.equals(p.getString(K_SERVER, "").replaceAll("/+$", "")) && topic.equals(p.getString(K_TOPIC, ""));
                String from = old ? p.getString(K_SINCE, "") : "";
                // a fixed moment, not "10m": else hours offline before the first alert would lose it
                if (from.isEmpty()) from = String.valueOf(System.currentTimeMillis() / 1000 - 600);
                p.edit().putString(sinceKey, from).apply();
            }
            long backoff = 2000;
            while (!ended) {
                HttpURLConnection c = null;
                try {
                    URL url = new URL(server + "/" + topic + "/json?since=" + URLEncoder.encode(p.getString(sinceKey, ""), "UTF-8"));
                    c = (HttpURLConnection) url.openConnection();
                    conn = c;
                    c.setConnectTimeout(15000);
                    c.setReadTimeout(100000);           // ntfy sends a keepalive every 45 s
                    if (!token.isEmpty()) c.setRequestProperty("Authorization", "Bearer " + token);
                    c.setRequestProperty("Connection", "keep-alive");
                    int code = c.getResponseCode();
                    if (code == 401 || code == 403) {
                        state("Login refused (HTTP " + code + ")");
                        c.disconnect();
                        fetchSources(getApplicationContext());       // the board may have a new login
                        pause(300000);
                        continue;
                    }
                    if (code != 200) throw new Exception("HTTP " + code);
                    lastLine = System.currentTimeMillis();
                    state("Connected");
                    backoff = 2000;
                    BufferedReader in = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8));
                    String line;
                    while (!ended && (line = in.readLine()) != null) {
                        if (ended) break;           // its successor fetches this one
                        lastLine = System.currentTimeMillis();
                        if (line.trim().isEmpty()) continue;
                        JSONObject m = new JSONObject(line);
                        if (!"message".equals(m.optString("event"))) continue;
                        if (wake != null) wake.acquire(10_000);      // stay awake until it is on the screen
                        String id = m.optString("id", "");
                        if (isNew(m, id)) {
                            show(m);
                            if (asksWhere(m)) Whereabouts.report(AlertService.this, 0, null);
                        }
                        if (!id.isEmpty()) p.edit().putString(sinceKey, id).apply();
                    }
                } catch (Exception e) {
                    if (ended) break;
                    state("Reconnecting (" + e.getClass().getSimpleName() + ")");
                } finally {
                    if (c != null) c.disconnect();
                }
                if (ended) break;
                pause(backoff);
                backoff = Math.min(backoff * 2, 60000);
            }
        }

        /** The engine was just started, and the board wants to know if this phone is with the bike. */
        private boolean asksWhere(JSONObject m) {
            JSONArray tags = m.optJSONArray("tags");
            if (tags == null || System.currentTimeMillis() / 1000 - m.optLong("time", 0) > 600) return false;
            for (int i = 0; i < tags.length(); i++) if ("tt_where".equals(tags.optString(i))) return true;
            return false;
        }

        /** Not seen before - neither this id, nor the same alert through the other address
         *  (the board uses the backup when its own server answers too late). */
        private boolean isNew(JSONObject m, String id) {
            synchronized (shown) {
                if (!id.isEmpty() && !shown.add(id)) return false;
                if (shown.size() > 200) shown.remove(shown.iterator().next());
                String text = m.optString("title") + "\n" + m.optString("message");
                long t = m.optLong("time", System.currentTimeMillis() / 1000);
                Object[] last = texts.put(text, new Object[]{t, this});
                if (texts.size() > 50) texts.remove(texts.keySet().iterator().next());
                return last == null || last[1] == this || Math.abs(t - (Long) last[0]) > 120;
            }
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

        NotificationChannel alert = new NotificationChannel(chAlert(ctx), "Alerts",
                popup ? NotificationManager.IMPORTANCE_HIGH : NotificationManager.IMPORTANCE_DEFAULT);
        alert.setDescription("Engine, places, battery and other alerts");
        alert.enableVibration(vib);
        alert.setSound(snd ? sound : null, snd ? aa : null);
        nm.createNotificationChannel(alert);

        // the other alerts without a sound (fuel, service, papers, problems, the test):
        // on top of the screen and vibrating, never a tone
        NotificationChannel quiet = new NotificationChannel(chQuiet(ctx), "Safety alerts (vibrate, no sound)",
                popup ? NotificationManager.IMPORTANCE_HIGH : NotificationManager.IMPORTANCE_DEFAULT);
        quiet.setDescription("Fuel, service, papers, TagTrail problems, the test - vibration only");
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

    /** Pop-ups are wanted, but Android's own settings hold them back (all notifications off, or a channel turned down). */
    static boolean popupBlocked(Context ctx) {
        if (Build.VERSION.SDK_INT < 26 || !flag(ctx, K_POPUP)) return false;
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (!nm.areNotificationsEnabled()) return true;
        createChannels(ctx);
        for (String id : new String[]{chTheft(ctx), chBuzz(ctx), chQuiet(ctx), chAlert(ctx)}) {
            NotificationChannel ch = nm.getNotificationChannel(id);
            if (ch != null && ch.getImportance() < NotificationManager.IMPORTANCE_HIGH) return true;
        }
        return false;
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
        boolean bad = Watchdog.bad(this);
        String why = prefs(this).getString(Watchdog.K_WHY, "");
        Notification.Builder b = builder(CH_RUN)
                .setSmallIcon(R.drawable.ic_stat_tagtrail)
                .setColor(bad ? 0xFFDC2626 : 0xFF4F46E5)
                .setContentTitle(bad ? "The bike is NOT guarded" : "TagTrail is on guard")
                .setContentText(bad ? sentence(why) : "Waiting for alerts. No other app needed.")
                .setOngoing(true)
                .setContentIntent(openAlerts(0));
        if (Build.VERSION.SDK_INT < 26) b.setPriority(Notification.PRIORITY_MIN);
        return b.build();
    }

    private static String sentence(String s) {
        return s.isEmpty() ? "" : Character.toUpperCase(s.charAt(0)) + s.substring(1) + ".";
    }

    /** The small lasting notification says what is true now. */
    static void refreshRunning() {
        MAIN.post(() -> {
            AlertService s = self;
            if (s == null) return;
            try {
                ((NotificationManager) s.getSystemService(NOTIFICATION_SERVICE)).notify(RUN_ID, s.runningNotification());
            } catch (Exception ignored) {
            }
        });
    }

    /** From Watchdog: nobody watches the bike (vibrates, never a sound), or it is guarded again (quiet). */
    static void guardNote(Context ctx, boolean fine, long since, String why) {
        createChannels(ctx);
        String from = android.text.format.DateFormat.format("h:mm a", since).toString();
        String msg = fine ? "The board answers again. It was away from about " + from + "."
                : sentence(why) + " No theft alert can come since about " + from + ". Keep an eye on the bike.";
        Intent open = new Intent(ctx, MainActivity.class).setAction(Intent.ACTION_MAIN).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        Notification.Builder b = (Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(ctx, fine ? chInfo(ctx) : chQuiet(ctx)) : new Notification.Builder(ctx))
                .setSmallIcon(R.drawable.ic_stat_tagtrail)
                .setColor(fine ? 0xFF4F46E5 : 0xFFDC2626)
                .setContentTitle(fine ? "The bike is guarded again" : "The bike is NOT guarded")
                .setContentText(msg)
                .setStyle(new Notification.BigTextStyle().bigText(msg))
                .setAutoCancel(true)
                .setContentIntent(PendingIntent.getActivity(ctx, GUARD_ID, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE));
        if (Build.VERSION.SDK_INT < 26) {
            b.setPriority(fine ? Notification.PRIORITY_LOW : flag(ctx, K_POPUP) ? Notification.PRIORITY_HIGH : Notification.PRIORITY_DEFAULT);
            b.setDefaults(!fine && flag(ctx, K_VIBE) ? Notification.DEFAULT_VIBRATE : 0);
        }
        try {
            ((NotificationManager) ctx.getSystemService(NOTIFICATION_SERVICE)).notify(GUARD_ID, b.build());
        } catch (SecurityException ignored) {
        }
    }

    private synchronized void show(JSONObject m) {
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
            b.setPriority(hush || (!theft && !vibrateOnly && prio <= 2) ? Notification.PRIORITY_LOW
                    : popup ? Notification.PRIORITY_HIGH : Notification.PRIORITY_DEFAULT);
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
