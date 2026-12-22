package com.indexdesk.app.data

import android.content.Context

/** Where the server is and the token that opens it. Kept in app-private storage. */
class Prefs(context: Context) {
    private val sp = context.getSharedPreferences("indexdesk", Context.MODE_PRIVATE)

    var server: String
        get() = sp.getString("server", "") ?: ""
        set(v) = sp.edit().putString("server", v.trim().trimEnd('/')).apply()

    var token: String
        get() = sp.getString("token", "") ?: ""
        set(v) = sp.edit().putString("token", v.trim()).apply()

    var pushToken: String
        get() = sp.getString("push", "") ?: ""
        set(v) = sp.edit().putString("push", v).apply()

    val configured: Boolean get() = server.isNotBlank() && token.isNotBlank()
}
