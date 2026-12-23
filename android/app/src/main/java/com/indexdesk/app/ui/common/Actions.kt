package com.indexdesk.app.ui.common

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.widget.Toast
import androidx.browser.customtabs.CustomTabsIntent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.navigation.NavController
import com.indexdesk.app.data.Api
import com.indexdesk.app.ui.theme.Muted
import kotlinx.coroutines.launch

@Composable
fun TopBar(title: String, nav: NavController? = null, subtitle: String? = null, actions: @Composable RowScope.() -> Unit = {}) {
    TopAppBar(
        title = {
            Column {
                Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (subtitle != null) Text(subtitle, style = MaterialTheme.typography.labelSmall, color = Muted, maxLines = 1)
            }
        },
        navigationIcon = {
            if (nav != null) IconButton(onClick = { nav.popBackStack() }) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") }
        },
        actions = actions,
        windowInsets = WindowInsets(0, 0, 0, 0),
        colors = TopAppBarDefaults.topAppBarColors(containerColor = MaterialTheme.colorScheme.background),
    )
}

/** Runs a server action and shows the server's message if it fails. */
@Composable
fun rememberRunner(): (suspend () -> Unit) -> Unit {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    return remember(scope, ctx) {
        { block: suspend () -> Unit ->
            scope.launch {
                try {
                    block()
                } catch (e: Exception) {
                    toast(ctx, e.message ?: "That did not work")
                }
            }
            Unit
        }
    }
}

fun toast(ctx: Context, text: String) = Toast.makeText(ctx, text, Toast.LENGTH_LONG).show()

fun openUrl(ctx: Context, url: String) {
    runCatching { CustomTabsIntent.Builder().build().launchUrl(ctx, Uri.parse(url)) }
        .onFailure { runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } }
}

/** The broker's login page (Zerodha or Upstox), in the browser. It returns to your server, which saves the day's session. */
suspend fun startKiteLogin(ctx: Context, api: Api) {
    openUrl(ctx, api.kiteLogin().url)
}
