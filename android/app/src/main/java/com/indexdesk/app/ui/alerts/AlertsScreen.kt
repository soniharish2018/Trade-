package com.indexdesk.app.ui.alerts

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.AlertItem
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Empty
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Pill
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Up
import kotlinx.serialization.json.jsonPrimitive

private fun kindColor(k: String) = when (k) {
    "RISK", "APPROVAL" -> Down
    "TRADE", "EXIT" -> Up
    "LOGIN", "NEWS" -> Amber
    else -> Muted
}

@Composable
fun AlertsScreen(nav: NavController) {
    val app = LocalApp.current
    val vm: Loader<List<AlertItem>> = viewModel(key = "alerts") { Loader { app.api.alerts() } }
    val state by vm.state.collectAsStateWithLifecycle()
    LaunchedEffect(Unit) { app.alerts.collect { a -> vm.update { listOf(a) + it } } }
    Column {
        TopBar("Alerts", nav)
        Content(state, vm::refresh) { list ->
            if (list.isEmpty()) Empty("No alerts yet.")
            LazyColumn(contentPadding = PaddingValues(bottom = 16.dp)) {
                items(list, key = { it.id }) { a ->
                    val trade = a.data?.get("trade_id")?.jsonPrimitive?.content?.toLongOrNull()
                    Section(onClick = trade?.let { id -> { nav.navigate("trade/$id") } }) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Pill(words(a.kind), kindColor(a.kind))
                            Spacer(Modifier.width(8.dp))
                            Text(whenIst(a.ts), color = Muted, style = MaterialTheme.typography.labelSmall)
                        }
                        Text(a.title, style = MaterialTheme.typography.titleSmall, modifier = Modifier.padding(top = 4.dp))
                        if (a.body.isNotBlank()) Text(a.body, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }
    }
}
