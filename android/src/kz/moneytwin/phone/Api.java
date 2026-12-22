package kz.moneytwin.phone;

import android.content.Context;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import org.json.JSONException;
import org.json.JSONObject;

/** Запросы к облаку MoneyTwin. Адрес облака вшит при сборке, данные идут только туда. */
final class Api {
    static final class Refused extends Exception {
        final int status;

        Refused(int status, String message) {
            super(message);
            this.status = status;
        }
    }

    private Api() { }

    static JSONObject call(Context context, String token, String action, JSONObject args) throws IOException, Refused, JSONException {
        HttpURLConnection connection = (HttpURLConnection) new URL(context.getString(R.string.cloud_url)).openConnection();
        try {
            connection.setConnectTimeout(15_000);
            connection.setReadTimeout(20_000);
            connection.setInstanceFollowRedirects(false);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            if (!token.isEmpty()) connection.setRequestProperty("Authorization", "Bearer " + token);
            byte[] body = new JSONObject().put("action", action).put("args", args).toString().getBytes(StandardCharsets.UTF_8);
            connection.setFixedLengthStreamingMode(body.length);
            try (OutputStream output = connection.getOutputStream()) {
                output.write(body);
            }
            int status = connection.getResponseCode();
            JSONObject answer;
            try {
                answer = new JSONObject(read(status < 400 ? connection.getInputStream() : connection.getErrorStream()));
            } catch (JSONException error) {
                throw new IOException("bad answer");
            }
            if (status != 200) throw new Refused(status, answer.optString("error", "Облако MoneyTwin не ответило."));
            JSONObject data = answer.optJSONObject("data");
            return data == null ? new JSONObject() : data;
        } finally {
            connection.disconnect();
        }
    }

    private static String read(InputStream stream) throws IOException {
        if (stream == null) return "";
        try (InputStream input = stream) {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] part = new byte[4096];
            for (int size; output.size() < 100_000 && (size = input.read(part)) > 0; ) output.write(part, 0, size);
            return new String(output.toByteArray(), StandardCharsets.UTF_8);
        }
    }
}
