package io.github.shovonmandal.tagtrail;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.provider.Telephony;
import android.telephony.SmsMessage;
import android.util.Base64;

import org.json.JSONObject;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Forwards the SMS replies of your GPS trackers to TagTrail.
 *
 * A tracker answers an SMS command (STATUS#, WHERE#, ...) by SMS, to the phone that sent
 * it. That answer holds what the tracker does not send over the internet - the supply
 * voltage, whether it runs on the bike's battery or its own, the power mode, the engine
 * state - so it is worth having in TagTrail, not only in the Messages app.
 *
 * Only messages from a number saved as a tracker's SIM (Tracker panel) are forwarded; every
 * other SMS on the phone is left alone and never leaves it. The message also stays in the
 * Messages app as usual.
 */
public class SmsReceiver extends BroadcastReceiver {

    static final String PREFS = "tagtrail";
    static final String KEY_PHONES = "tracker_phones";   // comma separated, last 10 digits of each number

    static String last10(String number) {
        StringBuilder d = new StringBuilder();
        for (char ch : (number == null ? "" : number).toCharArray()) if (Character.isDigit(ch)) d.append(ch);
        String s = d.toString();
        return s.length() > 10 ? s.substring(s.length() - 10) : s;
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        if (!Telephony.Sms.Intents.SMS_RECEIVED_ACTION.equals(intent.getAction())) return;
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String phones = "," + prefs.getString(KEY_PHONES, "") + ",";
        String base = prefs.getString("server_url", "");
        if (base.isEmpty() || phones.length() <= 2) return;

        // a long reply arrives in several parts: join them per sender
        Map<String, StringBuilder> bySender = new LinkedHashMap<>();
        long ts = System.currentTimeMillis() / 1000;
        SmsMessage[] parts = Telephony.Sms.Intents.getMessagesFromIntent(intent);
        if (parts == null) return;
        for (SmsMessage m : parts) {
            if (m == null) continue;
            String from = m.getOriginatingAddress();
            if (!phones.contains("," + last10(from) + ",")) continue;       // not a tracker: leave it alone
            bySender.computeIfAbsent(from, k -> new StringBuilder()).append(m.getMessageBody());
            ts = m.getTimestampMillis() / 1000;
        }
        if (bySender.isEmpty()) return;

        final PendingResult pending = goAsync();
        final long when = ts;
        final String user = prefs.getString("auth_user", ""), pass = prefs.getString("auth_pass", "");
        new Thread(() -> {
            try {
                for (Map.Entry<String, StringBuilder> e : bySender.entrySet()) {
                    post(base, user, pass, e.getKey(), e.getValue().toString(), when);
                }
            } finally {
                pending.finish();
            }
        }).start();
    }

    private static void post(String base, String user, String pass, String from, String text, long ts) {
        HttpURLConnection c = null;
        try {
            JSONObject body = new JSONObject();
            body.put("from", from);
            body.put("text", text);
            body.put("ts", ts);
            byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
            String url = base.replaceAll("/+$", "") + "/api/sms-in";
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(15000);
            c.setReadTimeout(15000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            if (!pass.isEmpty()) {
                String token = Base64.encodeToString((user + ":" + pass).getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
                c.setRequestProperty("Authorization", "Basic " + token);
            }
            try (OutputStream os = c.getOutputStream()) {
                os.write(data);
            }
            c.getResponseCode();
        } catch (Exception ignored) {
            // no network right now: the reply is still in the Messages app
        } finally {
            if (c != null) c.disconnect();
        }
    }
}
