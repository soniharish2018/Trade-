package com.indexdesk.app.ui.index

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.PacketView
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Muted

/** Exactly what the models were given for one decision. */
@Composable
fun PacketScreen(nav: NavController, id: Long) {
    val app = LocalApp.current
    val vm: Loader<PacketView> = viewModel(key = "packet-$id") { Loader { app.api.packet(id) } }
    val state by vm.state.collectAsStateWithLifecycle()
    Column {
        TopBar("Facts the model read", nav, subtitle = vm.data?.let { "${it.index} · ${whenIst(it.ts)}" })
        Content(state, vm::refresh) { p ->
            val groups = p.facts.groupBy { it.group }
            LazyColumn {
                item {
                    Text(
                        "Every line has an id. A model must cite ids for what it relies on; answers citing facts that do not exist are rejected.",
                        color = Muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(16.dp),
                    )
                }
                items(groups.keys.toList()) { g ->
                    Section(g.replaceFirstChar { it.uppercase() }) {
                        groups.getValue(g).forEach { f ->
                            if (g == "bars") {
                                Text(f.id, color = Muted, style = MaterialTheme.typography.labelSmall)
                                Text(
                                    f.text, fontFamily = FontFamily.Monospace, fontSize = 11.sp,
                                    modifier = Modifier.horizontalScroll(rememberScrollState()).padding(bottom = 8.dp),
                                )
                            } else {
                                Text(
                                    buildAnnotatedString {
                                        withStyle(SpanStyle(color = Muted)) { append("${f.id}  ") }
                                        append(f.text)
                                    },
                                    style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(vertical = 3.dp),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
