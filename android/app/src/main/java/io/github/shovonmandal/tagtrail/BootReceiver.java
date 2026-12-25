package io.github.shovonmandal.tagtrail;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * After a reboot or an app update, start listening for alerts again (if it was on). Also the
 * look-in every 15 minutes: restarts the listener if the phone stopped it.
 */
public class BootReceiver extends BroadcastReceiver {
    static final String CHECK = "io.github.shovonmandal.tagtrail.CHECK_ALERTS";

    @Override
    public void onReceive(Context ctx, Intent intent) {
        String a = intent == null ? "" : intent.getAction();
        if (Intent.ACTION_BOOT_COMPLETED.equals(a) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(a) || CHECK.equals(a)) {
            AlertService.scheduleCheck(ctx);     // first: starting may be refused, the next look-in must still come
            AlertService.start(ctx);
            BikeWidget.refresh(ctx);
        }
    }
}
