package io.github.shovonmandal.tagtrail;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.PowerManager;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Who watches the watchman: when the power or internet at home goes, the board cannot send an alert, not
 * even about itself. So every 15 minutes this phone asks the board whether it is at work. No answer:
 * the small lasting notification says at once that the bike is not guarded, and after half an hour
 * the phone vibrates once (short power cuts are common, and not worth waking anybody).
 */
class Watchdog {
    static final String K_SINCE = "guard_bad_since";     // first failed look, 0 = the board is at work
    static final String K_WHY = "guard_bad_why";
    static final String K_TOLD = "guard_told";
    static final String K_SEEN = "guard_seen";           // the last look that got an answer
    private static final long TELL_MS = 28 * 60_000L;    // the third look, 30 minutes after the first
    private static final long GAP_MS = 70 * 60_000L;     // no look for this long: the phone was off or offline

    static boolean bad(Context ctx) {
        return AlertService.prefs(ctx).getLong(K_SINCE, 0) > 0;
    }

    /** Not on the main thread. */
    static void look(Context context) {
        Context ctx = context.getApplicationContext();
        SharedPreferences p = AlertService.prefs(ctx);
        String base = p.getString(MainActivity.KEY_URL, "").replaceAll("/+$", "");
        if (base.isEmpty() || !AlertService.enabled(ctx) || !online(ctx)) return;    // no internet on the phone: says nothing about the board
        PowerManager pm = (PowerManager) ctx.getSystemService(Context.POWER_SERVICE);
        PowerManager.WakeLock wake = pm == null ? null : pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "TagTrail:guard");
        if (wake != null) wake.acquire(60_000);
        try {
            String why = ask(base, p);
            if (!why.isEmpty()) {                       // one lost request is nothing: ask once more
                Thread.sleep(5000);
                why = ask(base, p);
            }
            if (!why.isEmpty() && !online(ctx)) return;
            // away from home a board with only its home address can never answer
            if (why.equals(NO_ANSWER) && homeOnly(base)) return;
            note(ctx, p, why);
        } catch (InterruptedException ignored) {
        } finally {
            if (wake != null && wake.isHeld()) wake.release();
        }
    }

    private static synchronized void note(Context ctx, SharedPreferences p, String why) {
        long now = System.currentTimeMillis(), since = p.getLong(K_SINCE, 0), last = p.getLong(K_SEEN, 0);
        boolean told = p.getBoolean(K_TOLD, false);
        if (why.isEmpty()) {
            p.edit().putLong(K_SINCE, 0).putString(K_WHY, "").putBoolean(K_TOLD, false).putLong(K_SEEN, now).apply();
            if (told) AlertService.guardNote(ctx, true, since, "");
            if (since > 0) AlertService.refreshRunning();
            return;
        }
        long looked = p.getLong("guard_looked", 0);
        if (since == 0 || (!told && now - looked > GAP_MS)) since = now;
        p.edit().putLong(K_SINCE, since).putString(K_WHY, why).putLong("guard_looked", now).apply();
        AlertService.refreshRunning();
        if (!told && now - since >= TELL_MS) {
            p.edit().putBoolean(K_TOLD, true).apply();
            AlertService.guardNote(ctx, false, last > 0 && last < since ? last : since, why);
        }
    }

    private static final String NO_ANSWER = "your board does not answer. Its power or internet may be out";

    /** "" = at work, else what is wrong. */
    private static String ask(String base, SharedPreferences p) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(base + "/api/guard").openConnection();
            c.setConnectTimeout(10000);
            c.setReadTimeout(10000);
            String auth = MainActivity.authHeader(p);
            if (auth != null) c.setRequestProperty("Authorization", auth);
            int code = c.getResponseCode();
            if (code >= 500) return NO_ANSWER;               // Tailscale answers for a board that is off
            if (code != 200) return "";                      // password page, or a board that has not updated yet: it is up
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] buf = new byte[2048];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
            JSONObject j = new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
            return j.optBoolean("ok", true) ? "" : j.optString("why", "tracking on the board has stopped");
        } catch (Exception e) {
            return NO_ANSWER;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private static boolean online(Context ctx) {
        try {
            ConnectivityManager cm = (ConnectivityManager) ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
            Network n = cm.getActiveNetwork();
            NetworkCapabilities k = n == null ? null : cm.getNetworkCapabilities(n);
            return k != null && k.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED);
        } catch (Exception e) {
            return false;
        }
    }

    /** An address that works only at home (or only with the Tailscale app on). */
    static boolean homeOnly(String base) {
        String h = Uri.parse(base).getHost();
        if (h == null) return true;
        return !h.contains(".") || h.endsWith(".local") || h.endsWith(".lan")
                || h.matches("(10|127)\\..*|192\\.168\\..*|172\\.(1[6-9]|2\\d|3[01])\\..*|100\\.(6[4-9]|[7-9]\\d|1[01]\\d|12[0-7])\\..*");
    }
}
