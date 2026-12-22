package com.indexdesk.app.ui.index

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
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
import com.indexdesk.app.data.Decision
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Empty
import com.indexdesk.app.ui.common.Every
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Muted

/** Every answer from every model, newest first. */
@Composable
fun DecisionsScreen(nav: NavController) {
    val app = LocalApp.current
    var index by rememberSaveable { mutableStateOf<String?>(null) }
    val vm: Loader<List<Decision>> = viewModel(key = "decisions-$index") { Loader { app.api.decisions(index) } }
    val state by vm.state.collectAsStateWithLifecycle()
    Every(30_000) { vm.refresh() }
    LaunchedEffect(index) { app.live.events.collect { if (it.type == "cycle") vm.refresh() } }
    Column {
        TopBar("AI decisions", subtitle = "Scout every 5 minutes; decider when the scout sees a trade",
            actions = { IconButton(onClick = vm::refresh) { Icon(Icons.Filled.Refresh, "Refresh") } })
        Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf(null to "All", "NIFTY" to "NIFTY", "SENSEX" to "SENSEX", "BANKNIFTY" to "BANK NIFTY").forEach { (k, label) ->
                FilterChip(selected = index == k, onClick = { index = k }, label = { Text(label) })
            }
        }
        Content(state, vm::refresh) { list ->
            LazyColumn(contentPadding = PaddingValues(bottom = 16.dp)) {
                item {
                    Text(
                        "A trade is placed only when two models from different labs pick the same side and the plan passes every check. " +
                            "Tap an answer to see its reasoning, the option prices, the checks and the facts it read.",
                        color = Muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                    )
                }
                if (list.isEmpty()) item { Empty("No decisions yet. The models are asked while the market is open and trading is not switched off.") }
                items(list, key = { it.id }) { d -> DecisionCard(d) { id -> nav.navigate("packet/$id") } }
            }
        }
    }
}
