package io.github.shovonmandal.tagtrail;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.telephony.SmsManager;
import android.text.InputType;
import android.util.Base64;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.HttpAuthHandler;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * TagTrail for Android.
 *
 * The phone app is a viewer: the collector and server still run on a PC,
 * Raspberry Pi or VPS. The app remembers the server address, shows the
 * TagTrail map full screen, handles the optional password and saves
 * CSV / GPX exports to the Downloads folder.
 */
public class MainActivity extends Activity {

    private static final String PREFS = "tagtrail";
    private static final String KEY_URL = "server_url";
    private static final String KEY_USER = "auth_user";
    private static final String KEY_PASS = "auth_pass";
    private static final int REQ_STORAGE = 7;
    private static final int REQ_SMS = 8;
    private static final int REQ_NOTIFY = 9;
    private static final int REQ_FILE = 10;
    private ValueCallback<Uri[]> fileCallback;      // a page's <input type=file> waiting for the picker

    private static final int INK = Color.parseColor("#17262E");
    private static final int MUTED = Color.parseColor("#5B6B72");
    private static final int RED = Color.parseColor("#D9383A");

    private SharedPreferences prefs;
    private WebView webView;
    private String pendingHash = "";
    private int authTries = 0;
    private String[] pendingDownload; // url, contentDisposition, mimeType

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        AlertService.start(this);                    // own phone alerts, if switched on
        String url = prefs.getString(KEY_URL, "");
        pendingHash = hashFromIntent(getIntent());   // opened from a notification?
        if (url.isEmpty()) {
            showSetup(null);
        } else {
            showWeb(url);
        }
        Updater.check(this, prefs, false);           // newer app on GitHub? (at most every 6 hours)
    }

    /** A tagtrail://... deep link (from a notification) lands on the Alerts page. */
    private String hashFromIntent(Intent intent) {
        if (intent != null && intent.getData() != null
                && "tagtrail".equals(intent.getData().getScheme())) {
            return "#alerts";
        }
        return "";
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String hash = hashFromIntent(intent);
        if (!hash.isEmpty() && webView != null) {    // already open: just switch to Alerts
            webView.evaluateJavascript(
                "if(window.switchTab){switchTab('alerts');if(window.mobile&&mobile()&&window.sheet)sheet('full');}", null);
        }
    }

    // ------------------------------------------------------------------ setup screen
    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private void showSetup(String error) {
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.WHITE);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(24), dp(48), dp(24), dp(24));
        scroll.addView(box);

        TextView title = new TextView(this);
        title.setText("TagTrail");
        title.setTextSize(30);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(INK);
        box.addView(title);

        TextView help = new TextView(this);
        help.setText("Enter the address of the computer where TagTrail is running.\n\n"
                + "On a PC in the same WiFi: http://<PC IP>:8080\n"
                + "Find the PC IP with the command ipconfig (IPv4 Address).\n\n"
                + "On a VPS: http://your-server:8080 or your https address.");
        help.setTextSize(15);
        help.setTextColor(MUTED);
        help.setPadding(0, dp(12), 0, dp(20));
        box.addView(help);

        EditText input = new EditText(this);
        input.setHint("http://192.168.0.105:8080");
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setSingleLine(true);
        String saved = prefs.getString(KEY_URL, "");
        input.setText(saved.isEmpty() ? "http://" : saved);
        input.setSelection(input.getText().length());
        box.addView(input, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView err = new TextView(this);
        err.setTextColor(RED);
        err.setTextSize(14);
        err.setPadding(0, dp(8), 0, dp(8));
        if (error != null) err.setText(error);
        box.addView(err);

        ProgressBar spinner = new ProgressBar(this);
        spinner.setVisibility(View.GONE);
        box.addView(spinner);

        Button connect = new Button(this);
        connect.setText("Connect");
        box.addView(connect, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView note = new TextView(this);
        note.setText("\nKeep TagTrail running on that computer. The phone app only shows the map; "
                + "the computer collects the locations.\n\nFor phone alerts, use ntfy in TagTrail > Settings.");
        note.setTextSize(13);
        note.setTextColor(MUTED);
        box.addView(note);

        connect.setOnClickListener(v -> {
            String url = normalize(input.getText().toString());
            if (url == null) {
                err.setText("Please type an address like http://192.168.0.105:8080");
                return;
            }
            err.setText("");
            spinner.setVisibility(View.VISIBLE);
            connect.setEnabled(false);
            new Thread(() -> {
                String problem = check(url);
                new Handler(Looper.getMainLooper()).post(() -> {
                    spinner.setVisibility(View.GONE);
                    connect.setEnabled(true);
                    if (problem == null) {
                        prefs.edit().putString(KEY_URL, url).apply();
                        showWeb(url);
                    } else {
                        err.setText(problem);
                    }
                });
            }).start();
        });

        setContentView(scroll);
    }

    private static String normalize(String raw) {
        String u = raw.trim();
        if (u.isEmpty() || u.equals("http://") || u.equals("https://")) return null;
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://" + u;
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return URLUtil.isValidUrl(u) ? u : null;
    }

    /** Returns null when the server answers, otherwise a message for the user. */
    private String check(String base) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(base + "/api/status").openConnection();
            c.setConnectTimeout(6000);
            c.setReadTimeout(6000);
            String auth = authHeader();
            if (auth != null) c.setRequestProperty("Authorization", auth);
            int code = c.getResponseCode();
            if (code == 200 || code == 401) return null; // 401: password page will be asked in the app
            return "The address answered, but it does not look like TagTrail (HTTP " + code + ").";
        } catch (Exception e) {
            return "Could not reach " + base + ".\n\nCheck that:\n"
                    + "- TagTrail is running on the computer\n"
                    + "- the phone is on the same WiFi\n"
                    + "- Windows Firewall allows Python\n\n(" + e.getClass().getSimpleName() + ")";
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private void openDocument(String url, String name, String mime) {
        HttpURLConnection c = null;
        try {
            File dir = DocProvider.dir(this);
            File[] old = dir.listFiles();               // keep only the last few opened files
            if (old != null) for (File o : old) if (System.currentTimeMillis() - o.lastModified() > 3600_000L) o.delete();
            String safe = (name == null || name.isEmpty() ? "document" : name).replaceAll("[^A-Za-z0-9._ ()-]", "_");
            if (safe.startsWith(".")) safe = "file" + safe;
            File out = new File(dir, safe);
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(15000);
            c.setReadTimeout(60000);
            String auth = authHeader();
            if (auth != null) c.setRequestProperty("Authorization", auth);
            String cookies = CookieManager.getInstance().getCookie(url);
            if (cookies != null) c.setRequestProperty("Cookie", cookies);
            if (c.getResponseCode() != 200) throw new Exception("HTTP " + c.getResponseCode());
            try (InputStream in = c.getInputStream(); OutputStream o = new FileOutputStream(out)) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = in.read(buf)) > 0) o.write(buf, 0, n);
            }
            Uri uri = Uri.parse("content://" + DocProvider.AUTHORITY + "/" + Uri.encode(safe));
            String type = mime == null || mime.isEmpty() ? getContentResolver().getType(uri) : mime;
            Intent view = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, type)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            runOnUiThread(() -> {
                try {
                    startActivity(Intent.createChooser(view, "Open " + name).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
                } catch (Exception e) {
                    Toast.makeText(this, "No app on this phone can open " + name, Toast.LENGTH_LONG).show();
                }
            });
        } catch (Exception e) {
            runOnUiThread(() -> Toast.makeText(this, "Could not open " + name + ": " + e.getMessage(), Toast.LENGTH_LONG).show());
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private String authHeader() {
        String u = prefs.getString(KEY_USER, ""), p = prefs.getString(KEY_PASS, "");
        if (p.isEmpty()) return null;
        String token = Base64.encodeToString((u + ":" + p).getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
        return "Basic " + token;
    }

    // ------------------------------------------------------------------ map screen
    private void showWeb(String base) {
        webView = new WebView(this);
        WebSettings s = webView.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        s.setUserAgentString(s.getUserAgentString() + " TagTrailApp/1.0");
        CookieManager.getInstance().setAcceptCookie(true);

        webView.addJavascriptInterface(new Bridge(), "TagTrailApp");
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri target = request.getUrl();
                Uri home = Uri.parse(base);
                if (target.getHost() != null && target.getHost().equals(home.getHost())) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, target)); // outside links open in the browser
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showSetup("Could not open " + base + ".\n" + error.getDescription()
                            + "\n\nIs TagTrail running on the computer?");
                }
            }

            @Override
            public void onReceivedHttpAuthRequest(WebView view, HttpAuthHandler handler, String host, String realm) {
                authTries++;
                String u = prefs.getString(KEY_USER, ""), p = prefs.getString(KEY_PASS, "");
                if (authTries == 1 && !p.isEmpty()) {
                    handler.proceed(u, p);
                } else {
                    askPassword(handler, authTries > 1);
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                authTries = 0;
            }
        });

        // <input type="file"> (Documents: Add from PDF, Add file; Garage receipts): open the phone's picker
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                Intent pick;
                try {
                    pick = params.createIntent();
                } catch (Exception e) {
                    pick = new Intent(Intent.ACTION_GET_CONTENT).setType("*/*").addCategory(Intent.CATEGORY_OPENABLE);
                }
                if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) pick.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                try {
                    startActivityForResult(Intent.createChooser(pick, "Choose a file"), REQ_FILE);
                } catch (Exception e) {
                    fileCallback = null;
                    Toast.makeText(MainActivity.this, "No app to pick files on this phone", Toast.LENGTH_LONG).show();
                    return false;
                }
                return true;
            }
        });

        webView.setDownloadListener((url, userAgent, contentDisposition, mimeType, length) -> {
            pendingDownload = new String[]{url, contentDisposition, mimeType};
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q
                    && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE}, REQ_STORAGE);
            } else {
                startDownload();
            }
        });

        setContentView(webView);
        webView.loadUrl(base + "/" + pendingHash);
        pendingHash = "";
    }

    private void askPassword(HttpAuthHandler handler, boolean wrong) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(8), dp(20), 0);
        EditText pass = new EditText(this);
        pass.setHint("Password");
        pass.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        box.addView(pass);
        new AlertDialog.Builder(this)
                .setTitle(wrong ? "Wrong password, try again" : "TagTrail password")
                .setView(box)
                .setCancelable(false)
                .setPositiveButton("Open", (d, w) -> {
                    String p = pass.getText().toString();
                    prefs.edit().putString(KEY_USER, "tagtrail").putString(KEY_PASS, p).apply();
                    handler.proceed("tagtrail", p);
                })
                .setNegativeButton("Change server", (d, w) -> {
                    handler.cancel();
                    showSetup(null);
                })
                .show();
    }

    private void startDownload() {
        if (pendingDownload == null) return;
        String url = pendingDownload[0];
        String name = URLUtil.guessFileName(url, pendingDownload[1], pendingDownload[2]);
        try {
            DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
            String auth = authHeader();
            if (auth != null) r.addRequestHeader("Authorization", auth);
            String cookies = CookieManager.getInstance().getCookie(url);
            if (cookies != null) r.addRequestHeader("Cookie", cookies);
            r.setTitle(name);
            r.setMimeType(pendingDownload[2]);
            r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
            ((DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE)).enqueue(r);
            Toast.makeText(this, "Saving " + name + " to Downloads", Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, "Download failed: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
        pendingDownload = null;
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == REQ_STORAGE) {
            if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
                startDownload();
            } else {
                Toast.makeText(this, "Storage permission is needed to save the file", Toast.LENGTH_LONG).show();
                pendingDownload = null;
            }
        }
    }

    /** Called from the web page (Settings tab shows "Change server" inside the app). */
    private class Bridge {
        @JavascriptInterface
        public void changeServer() {
            runOnUiThread(() -> showSetup(null));
        }

        @JavascriptInterface
        public String version() {
            return Updater.installedName(MainActivity.this);
        }

        /** Settings > "Check for app update". */
        @JavascriptInterface
        public void checkUpdate() {
            runOnUiThread(() -> Updater.check(MainActivity.this, prefs, true));
        }

        /** Documents tab: fetch the file from TagTrail and open it in the phone's own viewer
         *  (PDF reader, gallery, Word ...). One tap, nothing left in Downloads. */
        @JavascriptInterface
        public void openFile(String url, String name, String mime) {
            new Thread(() -> openDocument(url, name, mime)).start();
        }

        /** "on" / "off" and what the listener is doing, for the Settings page. */
        @JavascriptInterface
        public String appAlerts() {
            boolean on = AlertService.enabled(MainActivity.this);
            return (on ? "on" : "off") + "|" + prefs.getString(AlertService.K_STATE, "")
                    + "|" + (AlertService.flag(MainActivity.this, AlertService.K_POPUP) ? 1 : 0)
                    + (AlertService.flag(MainActivity.this, AlertService.K_SOUND) ? 1 : 0)
                    + (AlertService.flag(MainActivity.this, AlertService.K_VIBE) ? 1 : 0);
        }

        /** Pop-up on screen, sound and vibration - each on or off, independently. */
        @JavascriptInterface
        public void setAlertFlags(boolean popup, boolean sound, boolean vibrate) {
            AlertService.setFlags(MainActivity.this, popup, sound, vibrate);
        }

        /** Open Android's own settings for the theft channel, to fine-tune sound per type. */
        @JavascriptInterface
        public void openAlertSettings() {
            try {
                Intent i = new Intent(android.provider.Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                        .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE, getPackageName())
                        .putExtra(android.provider.Settings.EXTRA_CHANNEL_ID, AlertService.chTheft(MainActivity.this));
                startActivity(i);
            } catch (Exception e) {
                startActivity(new Intent(android.provider.Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(android.provider.Settings.EXTRA_APP_PACKAGE, getPackageName()));
            }
        }

        /**
         * Turn TagTrail's own phone alerts on or off. On: ask the board for the alert server
         * address and token (/api/notify/app), allow notifications, start listening. The page
         * hears back through window.onAppAlerts("ok" | "error: ...").
         */
        @JavascriptInterface
        public void setAppAlerts(boolean on) {
            if (!on) {
                prefs.edit().putBoolean(AlertService.K_ON, false).apply();
                AlertService.stop(MainActivity.this);
                reply("ok");
                return;
            }
            if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                runOnUiThread(() -> requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIFY));
            }
            new Thread(() -> {
                try {
                    String base = prefs.getString(KEY_URL, "").replaceAll("/+$", "");
                    HttpURLConnection c = (HttpURLConnection) new URL(base + "/api/notify/app").openConnection();
                    c.setConnectTimeout(10000);
                    c.setReadTimeout(15000);
                    String auth = authHeader();
                    if (auth != null) c.setRequestProperty("Authorization", auth);
                    int code = c.getResponseCode();
                    java.io.InputStream is = code < 400 ? c.getInputStream() : c.getErrorStream();
                    StringBuilder sb = new StringBuilder();
                    if (is != null) {
                        java.io.BufferedReader r = new java.io.BufferedReader(new java.io.InputStreamReader(is, StandardCharsets.UTF_8));
                        String line;
                        while ((line = r.readLine()) != null) sb.append(line);
                    }
                    org.json.JSONObject j = new org.json.JSONObject(sb.length() > 0 ? sb.toString() : "{}");
                    if (code != 200 || !j.optBoolean("ok")) {
                        reply("error: " + j.optString("error", "HTTP " + code));
                        return;
                    }
                    prefs.edit()
                            .putString(AlertService.K_SERVER, j.getString("server"))
                            .putString(AlertService.K_TOPIC, j.getString("topic"))
                            .putString(AlertService.K_TOKEN, j.optString("token", ""))
                            .putBoolean(AlertService.K_ON, true)
                            .apply();
                    AlertService.start(MainActivity.this);
                    runOnUiThread(() -> askBatteryExemption());
                    reply("ok");
                } catch (Exception e) {
                    reply("error: " + e.getMessage());
                }
            }).start();
        }

        private void reply(String r) {
            String js = "window.onAppAlerts&&window.onAppAlerts(" + org.json.JSONObject.quote(r) + ")";
            runOnUiThread(() -> { if (webView != null) webView.evaluateJavascript(js, null); });
        }

        /**
         * The page tells the app which numbers belong to trackers (the SIM numbers saved in the
         * Tracker panel). SMS from those numbers - and only those - are forwarded to TagTrail
         * by SmsReceiver. The first time a number is saved, Android asks for SMS permission.
         */
        @JavascriptInterface
        public void setTrackerPhones(String csv) {
            StringBuilder out = new StringBuilder();
            for (String n : (csv == null ? "" : csv).split(",")) {
                String d = SmsReceiver.last10(n);
                if (d.length() >= 8) out.append(out.length() > 0 ? "," : "").append(d);
            }
            prefs.edit().putString(SmsReceiver.KEY_PHONES, out.toString()).apply();
            if (out.length() > 0) runOnUiThread(() -> askSmsPermission());
        }

        /** True once the app may read the trackers' SMS replies and send commands itself. */
        @JavascriptInterface
        public boolean smsReady() {
            return Build.VERSION.SDK_INT < 23 || (
                    checkSelfPermission(Manifest.permission.RECEIVE_SMS) == PackageManager.PERMISSION_GRANTED
                    && checkSelfPermission(Manifest.permission.SEND_SMS) == PackageManager.PERMISSION_GRANTED);
        }

        /**
         * Send one SMS command straight from the app, without opening the Messages app.
         * Only ever called when the owner taps a button. Returns "ok", or "permission" when
         * Android has not allowed it yet (the page then opens Messages instead).
         */
        @JavascriptInterface
        public String sendSms(String number, String text) {
            if (Build.VERSION.SDK_INT >= 23
                    && checkSelfPermission(Manifest.permission.SEND_SMS) != PackageManager.PERMISSION_GRANTED) {
                // tapping Send is a clear request: ask Android directly, even if "Not now" was chosen before
                runOnUiThread(() -> requestPermissions(new String[]{
                        Manifest.permission.RECEIVE_SMS, Manifest.permission.SEND_SMS}, REQ_SMS));
                return "permission";
            }
            try {
                SmsManager sms = Build.VERSION.SDK_INT >= 31
                        ? getSystemService(SmsManager.class) : SmsManager.getDefault();
                sms.sendTextMessage(number, null, text, null, null);
                return "ok";
            } catch (Exception e) {
                return "error: " + e.getMessage();
            }
        }
    }

    /** Alerts must arrive with the screen off: ask Android not to put TagTrail to sleep. */
    private void askBatteryExemption() {
        if (Build.VERSION.SDK_INT < 23) return;
        try {
            android.os.PowerManager pm = (android.os.PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null && pm.isIgnoringBatteryOptimizations(getPackageName())) return;
            Intent i = new Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName()));
            startActivity(i);
        } catch (Exception ignored) {
        }
    }

    private void askSmsPermission() {
        if (Build.VERSION.SDK_INT < 23) return;
        if (checkSelfPermission(Manifest.permission.RECEIVE_SMS) == PackageManager.PERMISSION_GRANTED
                && checkSelfPermission(Manifest.permission.SEND_SMS) == PackageManager.PERMISSION_GRANTED) return;
        if (prefs.getBoolean("sms_asked", false)) return;          // asked once; Settings can change it later
        prefs.edit().putBoolean("sms_asked", true).apply();
        new AlertDialog.Builder(this)
                .setTitle("Read your tracker's SMS replies?")
                .setMessage("Your GPS tracker answers commands by SMS. TagTrail can read those answers - only "
                        + "from the tracker numbers you saved - to show the battery voltage and power source, "
                        + "and send commands without opening Messages. No other SMS is read.")
                .setPositiveButton("Allow", (d, w) -> requestPermissions(new String[]{
                        Manifest.permission.RECEIVE_SMS, Manifest.permission.SEND_SMS}, REQ_SMS))
                .setNegativeButton("Not now", null)
                .show();
    }

    // ------------------------------------------------------------------ lifecycle
    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_FILE || fileCallback == null) return;
        Uri[] picked = null;
        if (resultCode == RESULT_OK && data != null) {
            if (data.getClipData() != null) {
                picked = new Uri[data.getClipData().getItemCount()];
                for (int i = 0; i < picked.length; i++) picked[i] = data.getClipData().getItemAt(i).getUri();
            } else if (data.getData() != null) {
                picked = new Uri[]{data.getData()};
            }
        }
        fileCallback.onReceiveValue(picked);
        fileCallback = null;
    }

    @Override
    protected void onResume() {
        super.onResume();
        Updater.resume(this);                         // back from "allow installing updates"
        if (webView != null) {
            webView.onResume();
            // pick up new locations when the app comes back to the front
            webView.evaluateJavascript("typeof poll==='function' && poll(false)", null);
        }
    }

    @Override
    protected void onPause() {
        if (webView != null) webView.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (webView != null) webView.destroy();
        super.onDestroy();
    }
}
