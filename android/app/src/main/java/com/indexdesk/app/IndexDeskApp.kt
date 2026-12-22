package com.indexdesk.app

import android.app.Application
import com.google.firebase.FirebaseApp
import com.google.firebase.messaging.FirebaseMessaging
import com.indexdesk.app.data.AlertItem
import com.indexdesk.app.data.Api
import com.indexdesk.app.data.LiveSocket
import com.indexdesk.app.data.Prefs
import com.indexdesk.app.data.Trade
import com.indexdesk.app.push.Notifier
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.jsonPrimitive

/** Everything the screens share. Built once, by hand: the app is small enough not to need a DI framework. */
class AppContainer(app: Application) {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    val prefs = Prefs(app)
    val api = Api(prefs)
    val live = LiveSocket(api, scope)
    val notifier = Notifier(app)

    private val _proposals = MutableStateFlow<Map<Long, Trade>>(emptyMap())
    /** Trades waiting for your approval. */
    val proposals: StateFlow<Map<Long, Trade>> = _proposals
    private val _alerts = MutableSharedFlow<AlertItem>(extraBufferCapacity = 16)
    val alerts: SharedFlow<AlertItem> = _alerts

    @Volatile var foreground = false

    init {
        scope.launch {
            live.events.collect { ev ->
                when (ev.type) {
                    "trade" -> runCatching { api.json.decodeFromJsonElement(Trade.serializer(), ev.data) }.getOrNull()?.let(::track)
                    "alert" -> runCatching { api.json.decodeFromJsonElement(AlertItem.serializer(), ev.data) }.getOrNull()?.let { a ->
                        _alerts.tryEmit(a)
                        // Without Firebase, alerts that arrive over the live connection still reach the notification shade.
                        if (!foreground && prefs.pushToken.isBlank()) {
                            notifier.show(a.kind, a.title, a.body, a.data?.get("trade_id")?.jsonPrimitive?.content)
                        }
                    }
                }
            }
        }
    }

    fun track(t: Trade) {
        if (t.origin != "desk") return
        _proposals.update { m -> if (t.state == "PROPOSED") m + (t.id to t) else m - t.id }
    }

    fun forget(id: Long) = _proposals.update { it - id }

    /** Send this phone's push token to the server. Does nothing when Firebase is not set up in this build. */
    fun registerPush() {
        val fm = runCatching { FirebaseMessaging.getInstance() }.getOrNull() ?: return
        fm.token.addOnSuccessListener { t ->
            prefs.pushToken = t
            if (prefs.configured) scope.launch { runCatching { api.registerDevice(t) } }
        }
    }
}

class IndexDeskApp : Application() {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        runCatching { FirebaseApp.initializeApp(this) }
        container = AppContainer(this)
        container.notifier.createChannels()
    }
}
