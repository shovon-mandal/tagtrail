package io.github.shovonmandal.tagtrail;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * After a reboot or an app update, start listening for alerts again (if it was on). Also the
 * look-in every 15 minutes: restarts the listener if the phone stopped it, and asks whether the board is
 * still at work (Watchdog).
 */
public class BootReceiver extends BroadcastReceiver {
    static final String CHECK = "io.github.shovonmandal.tagtrail.CHECK_ALERTS";

    @Override
    public void onReceive(Context ctx, Intent intent) {
        String a = intent == null ? "" : intent.getAction();
        if (Whereabouts.AGAIN.equals(a)) {
            Whereabouts.report(ctx, intent.getIntExtra("step", 9), null);
            return;
        }
        if (Intent.ACTION_BOOT_COMPLETED.equals(a) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(a) || CHECK.equals(a)) {
            AlertService.scheduleCheck(ctx);     // first: starting may be refused, the next look-in must still come
            AlertService.start(ctx);
            BikeWidget.refresh(ctx);
            Context app = ctx.getApplicationContext();
            new Thread(() -> Watchdog.look(app), "tagtrail-guard").start();      // the service keeps the app alive meanwhile
        }
    }
}
