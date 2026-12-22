package com.indexdesk.app.data

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import kotlin.math.min

/** One live connection to the server. Reconnects by itself with growing pauses. */
class LiveSocket(private val api: Api, private val scope: CoroutineScope) {
    private val _events = MutableSharedFlow<LiveEvent>(extraBufferCapacity = 512, onBufferOverflow = BufferOverflow.DROP_OLDEST)
    val events: SharedFlow<LiveEvent> = _events
    private val _connected = MutableStateFlow(false)
    val connected: StateFlow<Boolean> = _connected

    private var job: Job? = null
    @Volatile private var socket: WebSocket? = null
    @Volatile private var chain: String? = null

    fun start() {
        if (job?.isActive == true || api.server.isBlank()) return
        job = scope.launch {
            var pause = 1_000L
            while (isActive) {
                val closed = CompletableDeferred<Unit>()
                val url = api.server.replaceFirst("http", "ws") + "/api/live"
                val req = Request.Builder().url(url).header("Authorization", "Bearer ${api.token}").build()
                socket = api.http.newWebSocket(req, object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        _connected.value = true
                        pause = 1_000L
                        chain?.let { webSocket.send("{\"chain\":\"$it\"}") }
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        runCatching {
                            val o = api.json.parseToJsonElement(text).jsonObject
                            _events.tryEmit(LiveEvent(o["type"]?.jsonPrimitive?.content ?: "", o["data"] ?: JsonNull))
                        }
                    }

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                        closed.complete(Unit)
                    }

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        closed.complete(Unit)
                    }
                })
                closed.await()
                _connected.value = false
                socket = null
                delay(pause)
                pause = min(pause * 2, 30_000L)
            }
        }
    }

    fun stop() {
        job?.cancel()
        job = null
        socket?.close(1000, null)
        socket = null
        _connected.value = false
    }

    fun restart() {
        stop()
        start()
    }

    /** Ask for live option-chain updates of one index, or none. */
    fun watchChain(code: String?) {
        chain = code
        socket?.send("{\"chain\":${if (code == null) "null" else "\"$code\""}}")
    }
}
