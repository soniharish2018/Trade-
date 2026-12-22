package com.indexdesk.app

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.mutableStateOf
import com.indexdesk.app.ui.nav.App
import com.indexdesk.app.ui.theme.IndexDeskTheme

class MainActivity : ComponentActivity() {
    private val open = mutableStateOf<String?>(null)
    private val container get() = (application as IndexDeskApp).container

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        open.value = intent?.getStringExtra("open")
        setContent {
            IndexDeskTheme {
                App(container, open.value) { open.value = null }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        open.value = intent.getStringExtra("open")
    }

    override fun onStart() {
        super.onStart()
        container.foreground = true
        if (container.prefs.configured) container.live.start()
    }

    override fun onStop() {
        super.onStop()
        container.foreground = false
    }
}
