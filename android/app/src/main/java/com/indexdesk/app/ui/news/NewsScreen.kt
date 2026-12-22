package com.indexdesk.app.ui.news

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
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
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.NewsItem
import com.indexdesk.app.ui.common.Bullets
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Empty
import com.indexdesk.app.ui.common.Every
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Pill
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.ago
import com.indexdesk.app.ui.common.openUrl
import com.indexdesk.app.ui.common.signed
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor

private val FILTERS = listOf(null to "All", "NIFTY" to "NIFTY", "SENSEX" to "SENSEX", "BANKNIFTY" to "BANK NIFTY")

@Composable
fun NewsScreen(nav: NavController, initial: String? = null) {
    val app = LocalApp.current
    var index by rememberSaveable { mutableStateOf(initial) }
    val vm: Loader<List<NewsItem>> = viewModel(key = "news-$index") { Loader { app.api.news(index) } }
    val state by vm.state.collectAsStateWithLifecycle()
    Every(60_000) { vm.refresh() }
    LaunchedEffect(index) { app.live.events.collect { if (it.type == "news") vm.refresh() } }
    Column {
        TopBar("News", if (initial != null) nav else null, subtitle = "Assessed by the AI for its effect on each index",
            actions = { IconButton(onClick = vm::refresh) { Icon(Icons.Filled.Refresh, "Refresh") } })
        Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FILTERS.forEach { (k, label) -> FilterChip(selected = index == k, onClick = { index = k }, label = { Text(label) }) }
        }
        Content(state, vm::refresh) { list ->
            if (list.isEmpty()) Empty("No market-moving news in the last day.")
            LazyColumn(contentPadding = PaddingValues(bottom = 16.dp)) {
                items(list, key = { it.id }) { NewsCard(it, index) }
            }
        }
    }
}

@Composable
private fun NewsCard(n: NewsItem, index: String?) {
    val ctx = LocalContext.current
    var open by rememberSaveable(n.id) { mutableStateOf(false) }
    val impact = (index?.let { n.impactByIndex[it] } ?: n.impact).toDouble()
    Section(onClick = { open = !open }) {
        Row(verticalAlignment = Alignment.Top) {
            Column(Modifier.weight(1f)) {
                Text(n.headline, style = MaterialTheme.typography.bodyLarge)
                Text("${n.sources?.joinToString() ?: n.source} · ${ago(n.publishedAt)}", color = Muted, style = MaterialTheme.typography.labelSmall)
            }
            Pill(signed(impact, 0), signColor(impact), filled = kotlin.math.abs(impact) >= 50)
        }
        Spacer(Modifier.height(6.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Pill(words(n.verification), if (n.verification == "SINGLE_SOURCE") Amber else Up)
            Pill(words(n.pricedIn), Muted)
            Pill(words(n.horizon), Muted)
        }
        if (open) {
            Spacer(Modifier.height(8.dp))
            n.summary?.takeIf { it.isNotBlank() }?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
            if (n.keyPoints.isNotEmpty()) { Spacer(Modifier.height(6.dp)); Bullets(n.keyPoints) }
            if (n.rationale.isNotBlank()) Text(n.rationale, color = Muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 6.dp))
            Spacer(Modifier.height(6.dp))
            listOf("NIFTY" to "NIFTY 50", "SENSEX" to "SENSEX", "BANKNIFTY" to "BANK NIFTY").forEach { (k, label) ->
                val v = n.impactByIndex[k]?.toDouble()
                KeyValue("Effect on $label", v?.let { signed(it, 0) } ?: "—", signColor(v))
            }
            KeyValue("Category", words(n.category))
            KeyValue("Published", whenIst(n.publishedAt))
            KeyValue("Assessed by", if (n.method == "rules") "Keyword rules (model unavailable)" else n.method.substringAfterLast('/'))
            n.url?.let { u -> TextButton(onClick = { openUrl(ctx, u) }) { Text("Read the article") } }
        }
    }
}
