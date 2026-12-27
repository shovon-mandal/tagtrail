package io.github.shovonmandal.tagtrail;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Sign in to one more Google account on the phone, so TagTrail can show the tags of that account.
 *
 * Two steps, both on Google's own pages (the same two as login-tool/ on a PC):
 *   1. sign in: Google leaves a one-time code in the cookie "oauth_token"; the board swaps it (phone_login.py)
 *   2. the screen lock of that account's phone: Google's page hands over the key of the locations
 *      through window.mm.setVaultSharedKeys
 * The password is typed into Google's page and is not read here. Code and key go straight to the board
 * and are not kept on the phone. This screen runs in a process of its own with its own cookies, which
 * are removed before and after.
 */
public class LoginActivity extends Activity {

    static final String X_BASE = "base", X_AUTH = "auth", X_LABEL = "label", X_DARK = "dark", X_ERROR = "error", X_TAGS = "tags";
    private static final String GOOGLE = "https://accounts.google.com/", SETUP = GOOGLE + "EmbeddedSetup",
            UNLOCK = GOOGLE + "encryption/unlock/android?";
    private static boolean apart;                           // this process has its own web data folder

    private final Handler ui = new Handler(Looper.getMainLooper());
    private WebView web;
    private TextView title, where;
    private LinearLayout busy;
    private TextView busyText;
    private String unlockUrl = "", id = "";                 // from the board, after step 1
    private boolean askedAgain;                             // step 2 wanted its own sign-in
    private boolean done;

    static boolean possible() {
        return Build.VERSION.SDK_INT >= 28;
    }

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (!possible() || saved != null) {                 // Android closed it half-way: start again from the page
            finish();
            return;
        }
        if (!apart) {
            WebView.setDataDirectorySuffix("login");
            apart = true;
        }
        build(getIntent().getBooleanExtra(X_DARK, false));
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().removeAllCookies(x -> {
            if (done) return;
            web.loadUrl(SETUP);
            ui.postDelayed(this::lookForCode, 700);
        });
    }

    // ------------------------------------------------------------------ the screen
    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private TextView text(String s, int size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(size);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        return t;
    }

    private void build(boolean dark) {
        int page = dark ? 0xFF0F172A : Color.WHITE, ink = dark ? 0xFFF1F5F9 : 0xFF0F172A, muted = dark ? 0xFF94A3B8 : 0xFF64748B;
        View deco = getWindow().getDecorView();
        getWindow().setStatusBarColor(page);
        getWindow().setNavigationBarColor(page);
        if (!dark) deco.setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);

        LinearLayout all = new LinearLayout(this);
        all.setOrientation(LinearLayout.VERTICAL);
        all.setBackgroundColor(page);

        LinearLayout head = new LinearLayout(this);
        head.setGravity(Gravity.CENTER_VERTICAL);
        head.setPadding(dp(16), dp(10), dp(6), dp(10));
        LinearLayout words = new LinearLayout(this);
        words.setOrientation(LinearLayout.VERTICAL);
        title = text("Step 1 of 2: sign in to the other account", 15, ink, true);
        where = text("accounts.google.com", 12, muted, false);       // whose page this is
        words.addView(title);
        words.addView(where);
        head.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        TextView cancel = text("Cancel", 15, dark ? 0xFFA5B4FC : 0xFF4F46E5, true);
        cancel.setPadding(dp(12), dp(12), dp(12), dp(12));
        cancel.setOnClickListener(v -> end(null, null));
        head.addView(cancel);
        all.addView(head);

        busy = new LinearLayout(this);
        busy.setOrientation(LinearLayout.VERTICAL);
        busy.setGravity(Gravity.CENTER);
        busy.setPadding(dp(32), 0, dp(32), 0);
        busy.addView(new ProgressBar(this));
        busyText = text("", 15, muted, false);
        busyText.setGravity(Gravity.CENTER);
        busyText.setPadding(0, dp(16), 0, 0);
        busy.addView(busyText);
        busy.setVisibility(View.GONE);
        all.addView(busy, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        web.setWebViewClient(new Client());
        all.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(all);
    }

    private void showBusy(String s) {                       // null: Google's page again
        busyText.setText(s == null ? "" : s);
        busy.setVisibility(s == null ? View.GONE : View.VISIBLE);
        web.setVisibility(s == null ? View.VISIBLE : View.GONE);
    }

    /** Google's sign-in moves between these hosts only (its cookies are also set on youtube.com and google.<country>). */
    static boolean isGoogle(Uri u) {
        String h = u.getHost();
        return "https".equals(u.getScheme()) && h != null
                && h.matches("([a-z0-9-]+\\.)*(google\\.com|google\\.(com?\\.)?[a-z]{2}|youtube\\.com)");
    }

    private class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            return !isGoogle(request.getUrl());             // nothing else opens on this screen
        }

        @Override
        public void onPageStarted(WebView view, String url, android.graphics.Bitmap icon) {
            String host = Uri.parse(url).getHost();
            where.setText(host == null ? "" : host);
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (!unlockUrl.isEmpty() && askedAgain && url.startsWith("https://myaccount.google.com")) view.loadUrl(unlockUrl);
        }

        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request, WebResourceResponse response) {
            if (!request.isForMainFrame() || unlockUrl.isEmpty() || !request.getUrl().toString().startsWith(UNLOCK)) return;
            ui.post(() -> {
                if (done) return;
                if (askedAgain) {
                    end("Google did not open the screen lock page. Try again, or use the login tool on a PC.", null);
                    return;
                }
                askedAgain = true;                          // step 1 did not sign in this browser: the PC tool does it twice too
                title.setText("Step 2 of 2: the same account once more, then its phone's screen lock");
                view.loadUrl(GOOGLE);
            });
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
            if (request.isForMainFrame()) ui.post(() -> end("Google's page could not be opened. Check this phone's internet.", null));
        }

        @Override
        public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            ui.post(() -> end("The sign-in page was closed by Android. Try again.", null));
            return true;
        }
    }

    // ------------------------------------------------------------------ step 1: the one-time code
    private void lookForCode() {
        if (done || !unlockUrl.isEmpty()) return;
        String cookies = CookieManager.getInstance().getCookie(SETUP);
        if (cookies != null) {
            for (String c : cookies.split(";")) {
                String[] kv = c.trim().split("=", 2);
                if (kv.length == 2 && kv[0].equals("oauth_token") && !kv[1].isEmpty()) {
                    haveCode(kv[1]);
                    return;
                }
            }
        }
        ui.postDelayed(this::lookForCode, 500);
    }

    private void haveCode(String code) {
        showBusy("Signed in. Your board is talking to Google, this can take a minute.");
        send("/api/accounts/phone", new String[]{"code", code}, r -> {
            String url = r.optString("url");
            id = r.optString("id");
            if (!url.startsWith(UNLOCK) || id.isEmpty()) {
                end("The board gave an answer this app does not understand. Update both and try again.", null);
                return;
            }
            unlockUrl = url;
            title.setText("Step 2 of 2: screen lock of " + r.optString("email") + "'s phone");
            showBusy(null);
            web.addJavascriptInterface(new Keys(), "mm");   // the name Google's page calls
            web.loadUrl(unlockUrl);
        });
    }

    // ------------------------------------------------------------------ step 2: the key of the locations
    private class Keys {
        private boolean given;

        @JavascriptInterface
        public void setVaultSharedKeys(String account, String keys) {
            ui.post(() -> {
                String at = web.getUrl();
                if (given || done || at == null || !at.startsWith(GOOGLE)) return;
                given = true;
                haveKeys(keys);
            });
        }

        @JavascriptInterface
        public void closeView() {
            ui.post(() -> {
                if (!given) end("The screen lock step was not finished, so the locations cannot be read.", null);
            });
        }
    }

    private void haveKeys(String keys) {
        showBusy("Almost done. Your board is looking for the tags.");
        send("/api/accounts/phone/" + Uri.encode(id), new String[]{"keys", keys}, r -> {
            JSONArray tags = r.optJSONArray("tags");
            StringBuilder names = new StringBuilder();
            for (int i = 0; tags != null && i < tags.length(); i++) names.append(i > 0 ? ", " : "").append(tags.optString(i));
            end(null, names.toString());
        });
    }

    // ------------------------------------------------------------------ the board
    private interface Answer {
        void ok(JSONObject r);
    }

    private void send(String path, String[] kv, Answer then) {
        String base = getIntent().getStringExtra(X_BASE), auth = getIntent().getStringExtra(X_AUTH), label = getIntent().getStringExtra(X_LABEL);
        new Thread(() -> {
            HttpURLConnection c = null;
            JSONObject r = null;
            String problem = null;
            try {
                c = (HttpURLConnection) new URL(base + path).openConnection();
                c.setConnectTimeout(15000);
                c.setReadTimeout(130000);                   // the board waits for Google up to 100 seconds
                c.setRequestMethod("POST");
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                if (auth != null) c.setRequestProperty("Authorization", auth);
                // "consent": the page starts this screen only after its tick
                byte[] out = new JSONObject().put(kv[0], kv[1]).put("label", label == null ? "" : label).put("consent", true)
                        .toString().getBytes(StandardCharsets.UTF_8);
                c.getOutputStream().write(out);
                int code = c.getResponseCode();
                InputStream in = code < 400 ? c.getInputStream() : c.getErrorStream();
                ByteArrayOutputStream all = new ByteArrayOutputStream();
                byte[] buf = new byte[8192];
                int n;
                while (in != null && (n = in.read(buf)) > 0) all.write(buf, 0, n);
                try {
                    r = new JSONObject(new String(all.toByteArray(), StandardCharsets.UTF_8));
                } catch (org.json.JSONException e) {
                    problem = "The board did not understand (HTTP " + code + "). It may need its update first.";
                }
                if (r != null && code >= 400) problem = r.optString("error", "The board said no (HTTP " + code + ").");
            } catch (Exception e) {
                problem = "Your board did not answer. Check that TagTrail opens, then try again.";
            } finally {
                if (c != null) c.disconnect();
            }
            JSONObject answer = r;
            String bad = problem;
            ui.post(() -> {
                if (done) return;
                if (bad != null) end(bad, null);
                else then.ok(answer);
            });
        }).start();
    }

    // ------------------------------------------------------------------ the end
    /** Tags given: it worked. Error given: why not. Neither: cancelled. */
    private void end(String error, String tags) {
        if (done) return;
        done = true;
        ui.removeCallbacksAndMessages(null);
        if (tags != null) setResult(RESULT_OK, new Intent().putExtra(X_TAGS, tags));
        else if (error != null) setResult(RESULT_CANCELED, new Intent().putExtra(X_ERROR, error));
        forget();
        finish();
    }

    /** Leave nothing of the Google sign-in on this phone. */
    private void forget() {
        web.stopLoading();
        web.clearCache(true);
        web.clearHistory();
        WebStorage.getInstance().deleteAllData();
        CookieManager.getInstance().removeAllCookies(null);
        CookieManager.getInstance().flush();
    }

    @Override
    public void onBackPressed() {
        if (busy.getVisibility() != View.VISIBLE && web.canGoBack()) web.goBack();
        else end(null, null);
    }

    @Override
    protected void onDestroy() {
        ui.removeCallbacksAndMessages(null);
        if (web != null) {
            if (!done) forget();
            done = true;
            web.destroy();
        }
        super.onDestroy();
    }
}
