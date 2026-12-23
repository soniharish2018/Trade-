package com.indexdesk.app.ui.settings

import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Remove
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.ApiException
import com.indexdesk.app.data.CatalogEntry
import com.indexdesk.app.data.Models
import com.indexdesk.app.data.SettingsUpdate
import com.indexdesk.app.data.SettingsView
import com.indexdesk.app.ui.common.Confirm
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.rememberRunner
import com.indexdesk.app.ui.common.rupees
import com.indexdesk.app.ui.common.shortModel
import com.indexdesk.app.ui.common.startKiteLogin
import com.indexdesk.app.ui.common.toast
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Up

data class SettingsData(val settings: SettingsView, val catalog: List<CatalogEntry>)

private val MODES = listOf(
    "OFF" to "Off. Nothing is asked or traded.",
    "PAPER" to "Paper. The models trade with pretend money against real prices. Start here.",
    "APPROVE" to "Approve each trade. Real orders, but only after you tap Approve on your phone.",
    "AUTO" to "Automatic. Real orders without asking you, within your limits.",
)
private val INDICES = listOf("NIFTY" to "NIFTY 50", "SENSEX" to "SENSEX", "BANKNIFTY" to "BANK NIFTY")

@Composable
fun SettingsScreen(nav: NavController) {
    val app = LocalApp.current
    val vm: Loader<SettingsData> = viewModel(key = "settings") {
        Loader { SettingsData(app.api.settings(), runCatching { app.api.models().catalog }.getOrDefault(emptyList())) }
    }
    val state by vm.state.collectAsStateWithLifecycle()
    Column {
        TopBar("Settings", nav)
        Content(state, vm::refresh) { SettingsBody(nav, it, onSaved = { s -> vm.update { d -> d.copy(settings = s) } }) }
    }
}

@Composable
private fun SettingsBody(nav: NavController, data: SettingsData, onSaved: (SettingsView) -> Unit) {
    val app = LocalApp.current
    val ctx = LocalContext.current
    val act = rememberRunner()
    val s = data.settings
    var cfg by remember(s.trading) { mutableStateOf(s.trading) }
    var risk by remember(s.trading) { mutableStateOf(s.trading.riskPerTrade?.toLong()?.toString() ?: "") }
    var daily by remember(s.trading) { mutableStateOf(s.trading.maxDailyLoss?.toLong()?.toString() ?: "") }
    var models by remember(s.models) { mutableStateOf(s.models) }
    var budget by remember(s.budgetUsd) { mutableStateOf(num(s.budgetUsd, 2)) }
    var askLive by remember { mutableStateOf(false) }
    var askKill by remember { mutableStateOf(false) }

    fun tradingUpdate(confirm: Boolean) = SettingsUpdate(
        trading = cfg.copy(riskPerTrade = risk.toDoubleOrNull(), maxDailyLoss = daily.toDoubleOrNull()), confirmLive = confirm,
    )

    suspend fun save(u: SettingsUpdate) {
        try {
            onSaved(app.api.saveSettings(u))
            toast(ctx, "Saved")
        } catch (e: ApiException) {
            if (e.code == 428) askLive = true else throw e
        }
    }

    LazyColumn(contentPadding = PaddingValues(bottom = 24.dp)) {
        item {
            Section(s.kite.broker) {
                if (s.kite.connected) {
                    KeyValue("Status", "Connected", Up)
                    KeyValue("Session ends", whenIst(s.kite.expiresAt))
                    OutlinedButton(onClick = { act { app.api.kiteLogout(); onSaved(app.api.settings()) } }, modifier = Modifier.fillMaxWidth()) { Text("Disconnect") }
                } else {
                    Text("Log in once each trading day. ${s.kite.broker} ends every session early the next morning.", color = Muted, style = MaterialTheme.typography.bodySmall)
                    Button(onClick = { act { startKiteLogin(ctx, app.api) } }, modifier = Modifier.fillMaxWidth().padding(top = 8.dp)) { Text("Log in to ${s.kite.broker}") }
                }
            }
        }
        item {
            Section("Trading mode") {
                Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    MODES.forEach { (m, _) -> FilterChip(selected = cfg.mode == m, onClick = { cfg = cfg.copy(mode = m) }, label = { Text(m.lowercase().replaceFirstChar { it.uppercase() }) }) }
                }
                Text(MODES.first { it.first == cfg.mode }.second, style = MaterialTheme.typography.bodySmall, color = if (cfg.mode in setOf("APPROVE", "AUTO")) Amber else Muted, modifier = Modifier.padding(top = 6.dp))
            }
        }
        item {
            Section("Your limits") {
                Text("The models cannot change these. Live modes stay locked until both loss limits are set.", color = Muted, style = MaterialTheme.typography.bodySmall)
                Spacer(Modifier.height(8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    OutlinedTextField(risk, { risk = it.filter(Char::isDigit).take(8) }, label = { Text("Max loss per trade ₹") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.weight(1f))
                    OutlinedTextField(daily, { daily = it.filter(Char::isDigit).take(8) }, label = { Text("Max loss per day ₹") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.weight(1f))
                }
                Stepper("Most lots per trade", cfg.maxLots, 1..50) { cfg = cfg.copy(maxLots = it) }
                Stepper("Most trades per day", cfg.maxTradesPerDay, 1..10) { cfg = cfg.copy(maxTradesPerDay = it) }
                Stepper("Stop for the day after losses in a row", cfg.maxLossesInARow, 1..5) { cfg = cfg.copy(maxLossesInARow = it) }
                Stepper("Seconds to approve a trade", cfg.approvalSeconds, 30..300, step = 15) { cfg = cfg.copy(approvalSeconds = it) }
                Text("Lowest model confidence to trade: ${num(cfg.minConfidence, 0)}%", style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(top = 8.dp))
                Slider(value = cfg.minConfidence.toFloat(), onValueChange = { cfg = cfg.copy(minConfidence = it.toDouble()) }, valueRange = 50f..95f, steps = 8)
                Text("Indices to trade", style = MaterialTheme.typography.bodyMedium)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    INDICES.forEach { (k, label) ->
                        val on = k in cfg.indices
                        FilterChip(selected = on, onClick = { cfg = cfg.copy(indices = if (on) cfg.indices - k else cfg.indices + k) }, label = { Text(label) })
                    }
                }
                Button(
                    onClick = {
                        val goingLive = cfg.mode in setOf("APPROVE", "AUTO") && s.trading.mode !in setOf("APPROVE", "AUTO")
                        if (goingLive) askLive = true else act { save(tradingUpdate(false)) }
                    },
                    modifier = Modifier.fillMaxWidth().padding(top = 10.dp),
                ) { Text("Save trading settings") }
            }
        }
        item {
            Section("AI models (Hugging Face)") {
                Text(
                    "The scout reads all three indices every five minutes. The decider, from a different lab, is asked only when the scout sees a trade; " +
                        "both must pick the same side. Extra models are scored on paper and never trade.",
                    color = Muted, style = MaterialTheme.typography.bodySmall,
                )
                ModelPicker("Scout", models.scout, data.catalog) { models = models.copy(scout = it) }
                ModelPicker("Decider", models.decider, data.catalog) { models = models.copy(decider = it) }
                ModelPicker("Reviews open trades", models.manage, data.catalog, allowEmpty = "Same as the decider") { models = models.copy(manage = it) }
                ModelPicker("Reads the news", models.news, data.catalog) { models = models.copy(news = it) }
                ExtraModels(models, data.catalog) { models = it }
                OutlinedTextField(budget, { budget = it.filter { c -> c.isDigit() || c == '.' }.take(6) }, label = { Text("Daily spending cap, US$") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
                Button(onClick = { act { save(SettingsUpdate(models = models, budgetUsd = budget.toDoubleOrNull())) } }, modifier = Modifier.fillMaxWidth().padding(top = 10.dp)) {
                    Text("Save models")
                }
            }
        }
        item {
            Section("Alerts") {
                s.alerts.forEach { (kind, a) ->
                    val always = kind == "APPROVAL" || kind == "RISK"
                    Row(Modifier.fillMaxWidth().padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(a.label + if (always) " (always on)" else "", modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                        Switch(checked = a.on || always, enabled = !always, onCheckedChange = { on -> act { save(SettingsUpdate(alerts = mapOf(kind to on))) } })
                    }
                }
            }
        }
        item {
            Section("Rules the app always applies") {
                KeyValue("New entries", "${s.strategy.entryFrom} – ${s.strategy.entryTo}")
                KeyValue("Everything closed by", "15:05")
                KeyValue("Least reward to risk after costs", num(s.strategy.minRiskReward))
                KeyValue("Trades open at once", "1")
                Text("Every position has a stop-loss order resting at the exchange from the moment it is bought.", color = Muted, style = MaterialTheme.typography.labelSmall)
            }
        }
        item {
            Section("Server") {
                KeyValue("Address", app.prefs.server)
                OutlinedButton(onClick = { nav.navigate("setup") }, modifier = Modifier.fillMaxWidth()) { Text("Change server or token") }
            }
        }
        item {
            Button(
                onClick = { askKill = true },
                colors = ButtonDefaults.buttonColors(containerColor = Down, contentColor = Color.White),
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 10.dp),
            ) { Text("Stop trading and close everything") }
        }
    }

    if (askLive) LiveDialog(cfg.mode, risk.toDoubleOrNull(), daily.toDoubleOrNull(), s.kite.broker, onDismiss = { askLive = false }) {
        askLive = false
        act { save(tradingUpdate(true)) }
    }
    if (askKill) Confirm(
        "Stop trading now?", "Trading is switched off and every open position is sold at once. Pending entries are cancelled.",
        "Stop and close", danger = true,
        onConfirm = { act { app.api.kill(); onSaved(app.api.settings()); toast(ctx, "Trading stopped") } },
        onDismiss = { askKill = false },
    )
}

@Composable
private fun LiveDialog(mode: String, risk: Double?, daily: Double?, broker: String, onDismiss: () -> Unit, onConfirm: () -> Unit) {
    var understood by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Real orders, real money") },
        text = {
            Column {
                Text(
                    (if (mode == "AUTO") "The app will place orders in your $broker account without asking you. " else "The app will place real orders in your $broker account each time you approve one. ") +
                        "It stops for the day after losing ${rupees(daily)}, and sizes each trade to risk at most ${rupees(risk)}. " +
                        "A fast market can jump past a stop-loss, so a single trade can lose more.",
                )
                Spacer(Modifier.height(8.dp))
                Text(
                    "No AI model has a proven edge in trading, and SEBI found that nearly 9 in 10 individual F&O traders lost money in FY26. " +
                        "Run it on paper first and check the scoreboard.",
                    color = Amber, style = MaterialTheme.typography.bodySmall,
                )
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp).clickable { understood = !understood }) {
                    Checkbox(checked = understood, onCheckedChange = { understood = it })
                    Text("I understand and accept the risk", style = MaterialTheme.typography.bodyMedium)
                }
            }
        },
        confirmButton = {
            Button(onClick = onConfirm, enabled = understood && risk != null && daily != null,
                colors = ButtonDefaults.buttonColors(containerColor = Down, contentColor = Color.White)) { Text("Trade live") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun Stepper(label: String, value: Int, range: IntRange, step: Int = 1, onChange: (Int) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
        IconButton(onClick = { onChange((value - step).coerceIn(range)) }) { Icon(Icons.Filled.Remove, "Less") }
        Text("$value", style = MaterialTheme.typography.titleSmall, modifier = Modifier.width(36.dp))
        IconButton(onClick = { onChange((value + step).coerceIn(range)) }) { Icon(Icons.Filled.Add, "More") }
    }
}

private fun price(c: CatalogEntry) = "$${num(c.priceIn, 2)} in / $${num(c.priceOut, 2)} out per million tokens" + if (c.schema) "" else " · no strict JSON"

@Composable
private fun ModelPicker(label: String, value: String, catalog: List<CatalogEntry>, allowEmpty: String? = null, onPick: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Column(Modifier.padding(top = 10.dp)) {
        Text(label, color = Muted, style = MaterialTheme.typography.labelMedium)
        if (catalog.isEmpty()) {
            OutlinedTextField(value, onPick, singleLine = true, placeholder = { Text(allowEmpty ?: "org/model") }, modifier = Modifier.fillMaxWidth())
        } else Box {
            Row(Modifier.fillMaxWidth().clickable { open = true }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(if (value.isBlank()) allowEmpty ?: "Pick a model" else shortModel(value), style = MaterialTheme.typography.bodyLarge)
                    catalog.firstOrNull { it.id == value.substringBefore(':') }?.let { Text(price(it), color = Muted, style = MaterialTheme.typography.labelSmall) }
                }
                Icon(Icons.Filled.ArrowDropDown, null)
            }
            DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                if (allowEmpty != null) DropdownMenuItem(text = { Text(allowEmpty) }, onClick = { onPick(""); open = false })
                catalog.forEach { c ->
                    DropdownMenuItem(
                        text = {
                            Column {
                                Text(c.id, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text(price(c), color = Muted, style = MaterialTheme.typography.labelSmall)
                            }
                        },
                        onClick = { onPick(c.id); open = false },
                    )
                }
            }
        }
    }
}

@Composable
private fun ExtraModels(models: Models, catalog: List<CatalogEntry>, onChange: (Models) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Column(Modifier.padding(top = 10.dp)) {
        Text("Extra models to compare on paper (up to 4)", color = Muted, style = MaterialTheme.typography.labelMedium)
        Text(if (models.shadows.isEmpty()) "None" else models.shadows.joinToString { shortModel(it) }, style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.clickable(enabled = catalog.isNotEmpty()) { open = true }.padding(vertical = 6.dp))
    }
    if (open) AlertDialog(
        onDismissRequest = { open = false },
        confirmButton = { TextButton(onClick = { open = false }) { Text("Done") } },
        title = { Text("Compare models") },
        text = {
            LazyColumn {
                items(catalog.size) { i ->
                    val c = catalog[i]
                    val on = c.id in models.shadows
                    Row(Modifier.fillMaxWidth().clickable(enabled = on || models.shadows.size < 4) {
                        onChange(models.copy(shadows = if (on) models.shadows - c.id else models.shadows + c.id))
                    }, verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = on, onCheckedChange = null)
                        Column {
                            Text(shortModel(c.id), maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(price(c), color = Muted, style = MaterialTheme.typography.labelSmall)
                        }
                    }
                }
            }
        },
    )
}
