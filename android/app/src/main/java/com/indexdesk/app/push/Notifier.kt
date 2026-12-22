package com.indexdesk.app.push

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.indexdesk.app.MainActivity
import com.indexdesk.app.R

/** Notification channels match the server's alert kinds, so each kind can be silenced in Android settings too. */
class Notifier(private val context: Context) {
    private val channels = listOf(
        Triple("approval", "Trades waiting for approval", NotificationManager.IMPORTANCE_HIGH),
        Triple("risk", "Loss limits and order problems", NotificationManager.IMPORTANCE_HIGH),
        Triple("trade", "Entries and stop-loss orders", NotificationManager.IMPORTANCE_DEFAULT),
        Triple("exit", "Targets, stops and exits", NotificationManager.IMPORTANCE_DEFAULT),
        Triple("login", "Zerodha login reminders", NotificationManager.IMPORTANCE_DEFAULT),
        Triple("news", "Major market news", NotificationManager.IMPORTANCE_DEFAULT),
        Triple("level", "Levels, breakouts and breakdowns", NotificationManager.IMPORTANCE_LOW),
        Triple("system", "Data feed, models and server", NotificationManager.IMPORTANCE_LOW),
    )

    fun createChannels() {
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        channels.forEach { (id, name, importance) -> nm.createNotificationChannel(NotificationChannel(id, name, importance)) }
    }

    fun show(kind: String, title: String, body: String, tradeId: String? = null, id: Int = (System.currentTimeMillis() % Int.MAX_VALUE).toInt()) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val open = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra("open", if (tradeId != null) "trades" else "alerts")
        }
        val pi = PendingIntent.getActivity(context, id, open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = NotificationCompat.Builder(context, kind.lowercase().takeIf { k -> channels.any { it.first == k } } ?: "system")
            .setSmallIcon(R.drawable.ic_stat_alert)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(if (kind == "APPROVAL" || kind == "RISK") NotificationCompat.PRIORITY_HIGH else NotificationCompat.PRIORITY_DEFAULT)
            .setContentIntent(pi)
            .setAutoCancel(true)
            .build()
        runCatching { NotificationManagerCompat.from(context).notify(id, n) }
    }
}
