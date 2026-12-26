package io.github.shovonmandal.tagtrail;

import android.Manifest;
import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;

import org.json.JSONObject;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * "Riding without you" with the app closed: when the board says the engine was started, the app finds out
 * where this phone is and tells the board, which compares it with the bike. Only then, and twice more in
 * the first minutes of the ride - never all the time. The position goes to the owner's own board only.
 *
 * With the app closed Android gives a position only when its location permission is "Allow all the time".
 */
class Whereabouts {
    static final String AGAIN = "io.github.shovonmandal.tagtrail.WHERE_AGAIN";
    private static final int[] AGAIN_MIN = {3, 6};         // minutes until the next look
    private static final long WAIT_MS = 45_000;
    private static final long FRESH_NS = 60_000_000_000L;

    static boolean allowed(Context ctx) {
        return has(ctx, Manifest.permission.ACCESS_FINE_LOCATION) || has(ctx, Manifest.permission.ACCESS_COARSE_LOCATION);
    }

    static boolean allowedAlways(Context ctx) {
        return allowed(ctx) && (Build.VERSION.SDK_INT < 29 || has(ctx, Manifest.permission.ACCESS_BACKGROUND_LOCATION));
    }

    private static boolean has(Context ctx, String permission) {
        return ctx.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    /** Send this phone's position; `step` counts the looks of this ride. `done` runs at the end, always. */
    static void report(Context context, int step, Runnable done) {
        Context ctx = context.getApplicationContext();
        if (!allowed(ctx)) {
            if (done != null) done.run();
            return;
        }
        PowerManager pm = (PowerManager) ctx.getSystemService(Context.POWER_SERVICE);
        PowerManager.WakeLock wake = pm == null ? null : pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "TagTrail:where");
        if (wake != null) wake.acquire(WAIT_MS + 30_000);
        if (step < AGAIN_MIN.length) again(ctx, step);
        new Thread(() -> {
            try {
                Location l = find(ctx);
                if (l != null) send(ctx, l);
            } catch (Exception ignored) {                   // no position, no network: the next look tries again
            } finally {
                if (wake != null && wake.isHeld()) wake.release();
                if (done != null) done.run();
            }
        }, "tagtrail-where").start();
    }

    private static void again(Context ctx, int step) {
        AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        PendingIntent pi = PendingIntent.getBroadcast(ctx, 2,
                new Intent(ctx, BootReceiver.class).setAction(AGAIN).putExtra("step", step + 1),
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP,
                SystemClock.elapsedRealtime() + AGAIN_MIN[step] * 60_000L, pi);
    }

    /** The first exact position, or the best rough one after WAIT_MS. */
    private static Location find(Context ctx) throws InterruptedException {
        LocationManager lm = (LocationManager) ctx.getSystemService(Context.LOCATION_SERVICE);
        if (lm == null) return null;
        final Location[] best = {null};
        final CountDownLatch exact = new CountDownLatch(1);
        LocationListener listener = new LocationListener() {
            @Override
            public void onLocationChanged(Location l) {
                if (l == null || SystemClock.elapsedRealtimeNanos() - l.getElapsedRealtimeNanos() > FRESH_NS) return;
                synchronized (best) {
                    if (best[0] == null || l.getAccuracy() <= best[0].getAccuracy()) best[0] = l;
                }
                if (l.hasAccuracy() && l.getAccuracy() <= 60) exact.countDown();
            }

            // Android 10 and older call these; without them it crashes there
            @Override
            public void onStatusChanged(String provider, int status, Bundle extras) {
            }

            @Override
            public void onProviderEnabled(String provider) {
            }

            @Override
            public void onProviderDisabled(String provider) {
            }
        };
        boolean asked = false;
        try {
            List<String> on = lm.getProviders(true);
            for (String provider : new String[]{"fused", LocationManager.NETWORK_PROVIDER, LocationManager.GPS_PROVIDER}) {
                if (!on.contains(provider)) continue;
                try {
                    lm.requestLocationUpdates(provider, 1000, 0, listener, Looper.getMainLooper());
                    asked = true;
                } catch (SecurityException | IllegalArgumentException ignored) {      // only a rough position is allowed
                }
            }
            if (asked) exact.await(WAIT_MS, TimeUnit.MILLISECONDS);
        } finally {
            lm.removeUpdates(listener);
        }
        synchronized (best) {
            return best[0];
        }
    }

    private static void send(Context ctx, Location l) throws Exception {
        SharedPreferences p = AlertService.prefs(ctx);
        String base = p.getString(MainActivity.KEY_URL, "").replaceAll("/+$", "");
        if (base.isEmpty()) return;
        long age = (SystemClock.elapsedRealtimeNanos() - l.getElapsedRealtimeNanos()) / 1_000_000_000L;
        byte[] body = new JSONObject().put("lat", l.getLatitude()).put("lon", l.getLongitude())
                .put("acc", l.hasAccuracy() ? l.getAccuracy() : 500).put("age", Math.max(0, age))
                .toString().getBytes(StandardCharsets.UTF_8);
        HttpURLConnection c = (HttpURLConnection) new URL(base + "/api/me/location").openConnection();
        try {
            c.setConnectTimeout(10000);
            c.setReadTimeout(10000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            String auth = MainActivity.authHeader(p);
            if (auth != null) c.setRequestProperty("Authorization", auth);
            try (OutputStream o = c.getOutputStream()) {
                o.write(body);
            }
            c.getResponseCode();
        } finally {
            c.disconnect();
        }
    }
}
