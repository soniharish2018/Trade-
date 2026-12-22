package com.indexdesk.app.ui.setup

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import kotlinx.coroutines.launch

/** First run: where the server is and the token that opens it. */
@Composable
fun SetupScreen(onDone: () -> Unit) {
    val app = LocalApp.current
    val scope = rememberCoroutineScope()
    var server by remember { mutableStateOf(app.prefs.server.ifBlank { "https://" }) }
    var token by remember { mutableStateOf(app.prefs.token) }
    var show by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp)) {
        Spacer(Modifier.height(32.dp))
        Text("Index Desk", style = MaterialTheme.typography.headlineMedium)
        Text("Connect to your server", color = Muted)
        Spacer(Modifier.height(24.dp))
        OutlinedTextField(
            server, { server = it.trim() }, label = { Text("Server address") }, singleLine = true,
            placeholder = { Text("https://desk.example.com") },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(12.dp))
        OutlinedTextField(
            token, { token = it.trim() }, label = { Text("App token") }, singleLine = true,
            visualTransformation = if (show) VisualTransformation.None else PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth(),
            trailingIcon = { TextButton(onClick = { show = !show }) { Text(if (show) "Hide" else "Show") } },
        )
        Text(
            "The token is APP_TOKEN in the server's .env file. Use https; plain http is allowed only for a server on your own Wi-Fi.",
            color = Muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 8.dp),
        )
        error?.let { Text(it, color = Down, modifier = Modifier.padding(top = 12.dp)) }
        Spacer(Modifier.height(20.dp))
        Button(
            enabled = !busy && server.length > 10 && token.length >= 24,
            onClick = {
                val oldServer = app.prefs.server
                val oldToken = app.prefs.token
                app.prefs.server = server
                app.prefs.token = token
                busy = true
                error = null
                scope.launch {
                    try {
                        app.api.dashboard()
                        app.live.restart()
                        app.registerPush()
                        onDone()
                    } catch (e: Exception) {
                        app.prefs.server = oldServer
                        app.prefs.token = oldToken
                        error = e.message ?: "Could not connect"
                    } finally {
                        busy = false
                    }
                }
            },
            modifier = Modifier.fillMaxWidth(),
        ) {
            if (busy) CircularProgressIndicator(Modifier.height(18.dp)) else Text("Connect")
        }
    }
}
