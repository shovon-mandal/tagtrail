package io.github.shovonmandal.tagtrail;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * The app updates itself from GitHub. Every APK the "Build Android APK" workflow makes is put on the
 * android-latest release together with version.json ({"versionCode": .., "versionName": ..}).
 * On start (at most every 6 hours) and from Settings > "Check for app update" the app reads that file;
 * if the build is newer it asks, downloads the APK and opens Android's installer (one tap on Install).
 * All builds are signed with the same key (android/tagtrail.keystore), so they install over each other.
 */
final class Updater {
    private static final String BASE = "https://github.com/shovon-mandal/tagtrail/releases/download/android-latest/";
    private static final String K_LAST = "upd_last_check", K_SKIP = "upd_skip_code", K_SKIP_AT = "upd_skip_at";
    private static final long EVERY_MS = 6 * 3600_000L, LATER_MS = 24 * 3600_000L;
    private static File pending;      // downloaded, waiting for "install unknown apps" permission

    private Updater() {
    }

    static long installedCode(Activity a) {
        try {
            PackageInfo p = a.getPackageManager().getPackageInfo(a.getPackageName(), 0);
            return Build.VERSION.SDK_INT >= 28 ? p.getLongVersionCode() : p.versionCode;
        } catch (Exception e) {
            return 0;
        }
    }

    static String installedName(Activity a) {
        try {
            return a.getPackageManager().getPackageInfo(a.getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "?";
        }
    }

    /** manual: from the Settings button - always checks and always says what it found. */
    static void check(Activity a, SharedPreferences prefs, boolean manual) {
        long now = System.currentTimeMillis();
        if (!manual && now - prefs.getLong(K_LAST, 0) < EVERY_MS) return;
        prefs.edit().putLong(K_LAST, now).apply();
        new Thread(() -> {
            try {
                JSONObject j = new JSONObject(new String(get(BASE + "version.json"), StandardCharsets.UTF_8));
                long code = j.optLong("versionCode", 0);
                String name = j.optString("versionName", "");
                if (code <= installedCode(a)) {
                    if (manual) toast(a, "TagTrail app is up to date (" + installedName(a) + ")");
                    return;
                }
                if (!manual && prefs.getLong(K_SKIP, -1) == code && now - prefs.getLong(K_SKIP_AT, 0) < LATER_MS) return;
                a.runOnUiThread(() -> {
                    if (a.isFinishing()) return;
                    new AlertDialog.Builder(a)
                            .setTitle("TagTrail app update")
                            .setMessage("Version " + name + " is ready (you have " + installedName(a) + ").\n\n"
                                    + "Tap Update, then Install when Android asks.")
                            .setPositiveButton("Update", (d, w) -> download(a, code))
                            .setNegativeButton("Later", (d, w) -> prefs.edit().putLong(K_SKIP, code).putLong(K_SKIP_AT, System.currentTimeMillis()).apply())
                            .show();
                });
            } catch (Exception e) {
                if (manual) toast(a, "Could not check for an update: " + e.getMessage());
            }
        }).start();
    }

    private static void download(Activity a, long code) {
        toast(a, "Downloading the update...");
        new Thread(() -> {
            try {
                File f = new File(DocProvider.dir(a), "TagTrail-" + code + ".apk");
                try (OutputStream o = new FileOutputStream(f)) {
                    o.write(get(BASE + "TagTrail.apk"));
                }
                a.runOnUiThread(() -> install(a, f));
            } catch (Exception e) {
                toast(a, "Update download failed: " + e.getMessage());
            }
        }).start();
    }

    private static void install(Activity a, File f) {
        if (Build.VERSION.SDK_INT >= 26 && !a.getPackageManager().canRequestPackageInstalls()) {
            pending = f;                    // finished in resume() once the owner allows it
            toast(a, "Allow TagTrail to install updates, then come back");
            a.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + a.getPackageName())));
            return;
        }
        pending = null;
        Uri uri = Uri.parse("content://" + DocProvider.AUTHORITY + "/" + Uri.encode(f.getName()));
        Intent i = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            a.startActivity(i);
        } catch (Exception e) {
            toast(a, "Could not open the installer: " + e.getMessage());
        }
    }

    /** Back from the "install unknown apps" setting: carry on with the downloaded update. */
    static void resume(Activity a) {
        if (pending != null && pending.isFile()
                && (Build.VERSION.SDK_INT < 26 || a.getPackageManager().canRequestPackageInstalls())) {
            install(a, pending);
        }
    }

    private static byte[] get(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(15000);
        c.setReadTimeout(60000);
        c.setInstanceFollowRedirects(true);            // GitHub sends release files from another host (https -> https)
        c.setRequestProperty("User-Agent", "TagTrailApp");
        try {
            if (c.getResponseCode() != 200) throw new Exception("HTTP " + c.getResponseCode());
            try (InputStream in = c.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[65536];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                return out.toByteArray();
            }
        } finally {
            c.disconnect();
        }
    }

    private static void toast(Activity a, String msg) {
        a.runOnUiThread(() -> Toast.makeText(a, msg, Toast.LENGTH_LONG).show());
    }
}
