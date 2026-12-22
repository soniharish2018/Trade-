package com.indexdesk.app.push

import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import com.indexdesk.app.IndexDeskApp
import kotlinx.coroutines.launch

/** Push alerts from the server, through Firebase Cloud Messaging. */
class PushService : FirebaseMessagingService() {
    override fun onNewToken(token: String) {
        val c = (application as IndexDeskApp).container
        c.prefs.pushToken = token
        if (c.prefs.configured) c.scope.launch { runCatching { c.api.registerDevice(token) } }
    }

    override fun onMessageReceived(message: RemoteMessage) {
        val c = (application as IndexDeskApp).container
        val kind = message.data["kind"] ?: "SYSTEM"
        val title = message.notification?.title ?: message.data["title"] ?: "Index Desk"
        val body = message.notification?.body ?: message.data["body"] ?: ""
        c.notifier.show(kind, title, body, message.data["trade_id"])
    }
}
