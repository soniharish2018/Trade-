package com.indexdesk.app.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.KSerializer
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNamingStrategy
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.util.concurrent.TimeUnit

class ApiException(val code: Int, message: String) : Exception(message)

class Api(private val prefs: Prefs) {
    val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        coerceInputValues = true
        encodeDefaults = true
        isLenient = true
        namingStrategy = JsonNamingStrategy.SnakeCase
    }

    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(15, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    val server: String get() = prefs.server
    val token: String get() = prefs.token

    private fun request(path: String): Request.Builder =
        Request.Builder().url(prefs.server + path).header("Authorization", "Bearer ${prefs.token}")

    private suspend fun <T> call(req: Request, ser: KSerializer<T>): T = withContext(Dispatchers.IO) {
        val resp = try {
            http.newCall(req).execute()
        } catch (e: IOException) {
            throw ApiException(0, "Cannot reach the server: ${e.message ?: e.javaClass.simpleName}")
        }
        resp.use {
            val body = it.body?.string().orEmpty()
            if (!it.isSuccessful) {
                val detail = runCatching { json.parseToJsonElement(body).jsonObject["detail"]?.jsonPrimitive?.content }.getOrNull()
                throw ApiException(it.code, detail ?: if (it.code == 401) "Wrong app token" else "Server error ${it.code}")
            }
            json.decodeFromString(ser, body)
        }
    }

    private suspend fun <T> get(path: String, ser: KSerializer<T>): T = call(request(path).get().build(), ser)

    private suspend fun <T> post(path: String, ser: KSerializer<T>, body: String = "{}"): T =
        call(request(path).post(body.toRequestBody(JSON)).build(), ser)

    private suspend fun <T> put(path: String, ser: KSerializer<T>, body: String): T =
        call(request(path).put(body.toRequestBody(JSON)).build(), ser)

    suspend fun dashboard() = get("/api/dashboard", Dashboard.serializer())
    suspend fun index(code: String) = get("/api/index/$code", IndexDetail.serializer())
    suspend fun chain(code: String, expiry: String?) = get("/api/chain/$code" + (expiry?.let { "?expiry=$it" } ?: ""), Chain.serializer())
    suspend fun news(index: String?) = get("/api/news" + (index?.let { "?index=$it" } ?: ""), ListSerializer(NewsItem.serializer()))
    suspend fun global() = get("/api/global", GlobalView.serializer())
    suspend fun decisions(index: String?) = get("/api/decisions" + (index?.let { "?index=$it" } ?: ""), ListSerializer(Decision.serializer()))
    suspend fun packet(id: Long) = get("/api/packets/$id", PacketView.serializer())
    suspend fun trades(origin: String = "desk") = get("/api/trades?origin=$origin", ListSerializer(Trade.serializer()))
    suspend fun trade(id: Long) = get("/api/trades/$id", Trade.serializer())
    suspend fun approve(id: Long) = post("/api/trades/$id/approve", Ok.serializer())
    suspend fun reject(id: Long) = post("/api/trades/$id/reject", Ok.serializer())
    suspend fun exit(id: Long) = post("/api/trades/$id/exit", Ok.serializer())
    suspend fun kill() = post("/api/kill", Ok.serializer())
    suspend fun settings() = get("/api/settings", SettingsView.serializer())
    suspend fun saveSettings(u: SettingsUpdate) = put("/api/settings", SettingsView.serializer(), json.encodeToString(SettingsUpdate.serializer(), u))
    suspend fun models() = get("/api/models", ModelsView.serializer())
    suspend fun performance() = get("/api/performance", Performance.serializer())
    suspend fun alerts() = get("/api/alerts", ListSerializer(AlertItem.serializer()))
    suspend fun kiteLogin() = get("/api/kite/login", LoginUrl.serializer())
    suspend fun kiteLogout() = post("/api/kite/logout", Ok.serializer())
    suspend fun registerDevice(token: String) = post("/api/devices", Ok.serializer(), json.encodeToString(DeviceIn.serializer(), DeviceIn(token)))

    companion object {
        private val JSON = "application/json".toMediaType()
    }
}
