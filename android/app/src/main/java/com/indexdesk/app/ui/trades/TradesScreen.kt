package com.indexdesk.app.ui.trades

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.Trade
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Empty
import com.indexdesk.app.ui.common.Every
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.rememberRunner
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Muted

@Composable
fun TradesScreen(nav: NavController) {
    val app = LocalApp.current
    val act = rememberRunner()
    var origin by rememberSaveable { mutableStateOf("desk") }
    val vm: Loader<List<Trade>> = viewModel(key = "trades-$origin") { Loader { app.api.trades(origin) } }
    val state by vm.state.collectAsStateWithLifecycle()
    Every(5_000) { vm.refresh() }
    LaunchedEffect(origin) {
        app.live.events.collect { ev ->
            if (ev.type == "trade") {
                runCatching { app.api.json.decodeFromJsonElement(Trade.serializer(), ev.data) }.getOrNull()?.takeIf { it.origin == origin }?.let { t ->
                    vm.update { list -> if (list.any { it.id == t.id }) list.map { if (it.id == t.id) t else it } else listOf(t) + list }
                }
            }
        }
    }
    Column {
        TopBar("Trades", actions = { IconButton(onClick = vm::refresh) { Icon(Icons.Filled.Refresh, "Refresh") } })
        Row(Modifier.padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(selected = origin == "desk", onClick = { origin = "desk" }, label = { Text("Your trades") })
            FilterChip(selected = origin == "shadow", onClick = { origin = "shadow" }, label = { Text("Each model on paper") })
        }
        Content(state, vm::refresh) { list ->
            LazyColumn(contentPadding = PaddingValues(bottom = 16.dp)) {
                if (origin == "shadow") item {
                    Text(
                        "Every plan that passes the checks is also played out on paper for the model that made it, with the same rules, " +
                            "so you can compare models on your own market. See Performance for the scores.",
                        color = Muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(16.dp),
                    )
                }
                if (list.isEmpty()) item { Empty(if (origin == "desk") "No trades yet." else "No model paper trades yet.") }
                items(list.sortedByDescending { if (it.active) Long.MAX_VALUE else it.id }, key = { it.id }) { t ->
                    TradeCard(
                        t,
                        onOpen = { nav.navigate("trade/${t.id}") },
                        onExit = if (origin == "desk") ({ act { app.api.exit(t.id); vm.refresh() } }) else null,
                        onApprove = { act { app.api.approve(t.id); app.forget(t.id); vm.refresh() } },
                        onReject = { act { app.api.reject(t.id); app.forget(t.id); vm.refresh() } },
                    )
                }
            }
        }
    }
}
