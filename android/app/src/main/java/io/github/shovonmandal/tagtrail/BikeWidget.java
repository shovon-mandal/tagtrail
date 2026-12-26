package io.github.shovonmandal.tagtrail;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.text.format.DateFormat;
import android.view.View;
import android.widget.RemoteViews;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Date;

/**
 * Home screen widget: where the bike is and how far the fuel goes, in two lines.
 *
 * The board writes the text (/api/glance), so the widget only
 * shows it. It refreshes every 30 minutes, with the alert listener's look-in, when the app is left
 * and when the round arrow is tapped. Without an answer the last text stays, with its time.
 */
public class BikeWidget extends AppWidgetProvider {
    private static final String REFRESH = "io.github.shovonmandal.tagtrail.WIDGET_REFRESH";
    private static final String K_LAST = "widget_last";

    @Override
    public void onUpdate(Context ctx, AppWidgetManager m, int[] ids) {
        load(ctx);
    }

    @Override
    public void onReceive(Context ctx, Intent intent) {
        super.onReceive(ctx, intent);
        if (intent != null && REFRESH.equals(intent.getAction())) load(ctx);
    }

    private static int[] ids(Context ctx) {
        return AppWidgetManager.getInstance(ctx).getAppWidgetIds(new ComponentName(ctx, BikeWidget.class));
    }

    /** Ask for a refresh from anywhere in the app; nothing happens when no widget is placed. */
    static void refresh(Context ctx) {
        if (ids(ctx).length > 0) ctx.sendBroadcast(new Intent(ctx, BikeWidget.class).setAction(REFRESH));
    }

    private void load(Context ctx) {
        Context app = ctx.getApplicationContext();
        SharedPreferences p = app.getSharedPreferences(AlertService.PREFS, Context.MODE_PRIVATE);
        draw(app, p, true);
        final PendingResult done = goAsync();
        new Thread(() -> {
            try {
                String answer = fetch(p);
                if (answer != null) p.edit().putString(K_LAST, answer).apply();
                draw(app, p, false);
            } catch (Exception ignored) {
            } finally {
                if (done != null) done.finish();
            }
        }).start();
    }

    private static String fetch(SharedPreferences p) {
        String base = p.getString(MainActivity.KEY_URL, "");
        if (base.isEmpty()) return null;
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(base + "/api/glance").openConnection();
            c.setConnectTimeout(4000);
            c.setReadTimeout(4000);
            String auth = MainActivity.authHeader(p);
            if (auth != null) c.setRequestProperty("Authorization", auth);
            if (c.getResponseCode() != 200) return null;
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
            String s = new String(out.toByteArray(), StandardCharsets.UTF_8);
            new JSONObject(s);
            return s;
        } catch (Exception e) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private static void draw(Context ctx, SharedPreferences p, boolean busy) {
        RemoteViews v = new RemoteViews(ctx.getPackageName(), R.layout.widget_bike);
        String name = "TagTrail", line1 = "Open TagTrail first", line2 = "", time = "", state = "";
        try {
            JSONObject j = new JSONObject(p.getString(K_LAST, "{}"));
            if (j.has("line1")) {
                name = j.optString("name", name);
                line1 = j.optString("line1", "");
                line2 = j.optString("line2", "");
                state = j.optString("state", "");
                long ts = j.optLong("ts", 0) * 1000;
                if (ts > 0) time = DateFormat.format("d MMM, h:mm a", new Date(ts)).toString();
            }
        } catch (Exception ignored) {
        }
        boolean bad = state.equals("moved") || state.equals("theft");
        v.setTextViewText(R.id.w_name, name);
        v.setTextViewText(R.id.w_line1, line1);
        v.setTextColor(R.id.w_line1, bad ? 0xFFFCA5A5 : 0xFFFFFFFF);
        v.setTextViewText(R.id.w_line2, line2);
        v.setViewVisibility(R.id.w_line2, line2.isEmpty() ? View.GONE : View.VISIBLE);
        v.setTextViewText(R.id.w_time, busy ? "..." : time);

        Intent open = new Intent(ctx, MainActivity.class).setAction(Intent.ACTION_MAIN).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        v.setOnClickPendingIntent(R.id.w_root, PendingIntent.getActivity(ctx, 1, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE));
        Intent again = new Intent(ctx, BikeWidget.class).setAction(REFRESH);
        v.setOnClickPendingIntent(R.id.w_refresh, PendingIntent.getBroadcast(ctx, 2, again,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE));
        AppWidgetManager.getInstance(ctx).updateAppWidget(new ComponentName(ctx, BikeWidget.class), v);
    }
}
