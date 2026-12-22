package kz.moneytwin.phone;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import java.io.IOException;
import org.json.JSONException;
import org.json.JSONObject;

/** Отправка очереди. Без интернета Android запустит её сам, когда сеть появится, в том числе после перезагрузки. */
public final class SendJob extends JobService {
    private static final Object SENDING = new Object();

    static void schedule(Context context) {
        JobInfo job = new JobInfo.Builder(1, new ComponentName(context, SendJob.class))
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
                .setBackoffCriteria(30_000, JobInfo.BACKOFF_POLICY_EXPONENTIAL).build();
        context.getSystemService(JobScheduler.class).schedule(job);
    }

    @Override
    public boolean onStartJob(JobParameters params) {
        new Thread(() -> jobFinished(params, !sendAll(getApplicationContext())), "send").start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        return true;
    }

    /** true — очередь пуста; false — попробовать позже. Повтор безопасен: облако узнаёт запись по ref. */
    private static boolean sendAll(Context context) {
        synchronized (SENDING) {
            for (JSONObject item; (item = Journal.next(context)) != null; ) {
                String token = Journal.token(context), ref = item.optString("ref");
                if (token.isEmpty()) return true;
                try {
                    Api.call(context, token, "phone_add", new JSONObject().put("ref", ref).put("kind", item.optString("kind"))
                            .put("amount", item.optLong("amount")).put("day", item.optString("day")).put("memo", item.optString("memo")));
                    Journal.mark(context, ref, Journal.SENT, "");
                } catch (Api.Refused error) {
                    if (error.status == 401) {
                        // Пока шёл запрос, телефон могли подключить заново: новый ключ не трогаем.
                        if (!token.equals(Journal.token(context))) continue;
                        Journal.unlink(context, error.getMessage());
                        return true;
                    }
                    if (error.status != 400) {
                        Journal.mark(context, ref, Journal.WAIT, error.getMessage());
                        return false;
                    }
                    Journal.mark(context, ref, Journal.ERROR, error.getMessage());
                } catch (IOException error) {
                    Journal.mark(context, ref, Journal.WAIT, "нет связи, отправлю позже");
                    return false;
                } catch (JSONException error) {
                    Journal.mark(context, ref, Journal.ERROR, "не удалось подготовить запись");
                }
            }
            return true;
        }
    }
}
