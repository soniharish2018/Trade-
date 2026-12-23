package com.indexdesk.app.ui.nav

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.Newspaper
import androidx.compose.material.icons.filled.Psychology
import androidx.compose.material.icons.filled.SwapVert
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.indexdesk.app.AppContainer
import com.indexdesk.app.ui.alerts.AlertsScreen
import com.indexdesk.app.ui.chain.ChainScreen
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.actionLabel
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.rememberRunner
import com.indexdesk.app.ui.common.secondsLeft
import com.indexdesk.app.ui.dashboard.DashboardScreen
import com.indexdesk.app.ui.index.DecisionsScreen
import com.indexdesk.app.ui.index.IndexScreen
import com.indexdesk.app.ui.index.PacketScreen
import com.indexdesk.app.ui.news.NewsScreen
import com.indexdesk.app.ui.outlook.GlobalScreen
import com.indexdesk.app.ui.performance.PerformanceScreen
import com.indexdesk.app.ui.settings.SettingsScreen
import com.indexdesk.app.ui.setup.SetupScreen
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.trades.TradeScreen
import com.indexdesk.app.ui.trades.TradesScreen
import kotlinx.coroutines.delay

val LocalApp = staticCompositionLocalOf<AppContainer> { error("AppContainer not provided") }

private data class Tab(val route: String, val label: String, val icon: ImageVector)

private val TABS = listOf(
    Tab("home", "Home", Icons.Filled.Home),
    Tab("ai", "AI", Icons.Filled.Psychology),
    Tab("trades", "Trades", Icons.Filled.SwapVert),
    Tab("news", "News", Icons.Filled.Newspaper),
    Tab("more", "More", Icons.Filled.Menu),
)

@Composable
fun App(container: AppContainer, openTarget: String?, onOpened: () -> Unit) {
    CompositionLocalProvider(LocalApp provides container) {
        val nav = rememberNavController()
        val start = remember { if (container.prefs.configured) "home" else "setup" }
        val ctx = LocalContext.current
        val snackbar = remember { SnackbarHostState() }
        val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
        LaunchedEffect(Unit) {
            if (Build.VERSION.SDK_INT >= 33 &&
                ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
            ) permission.launch(Manifest.permission.POST_NOTIFICATIONS)
            if (container.prefs.configured) {
                container.live.start()
                container.registerPush()
            }
        }
        LaunchedEffect(Unit) {
            container.alerts.collect { a -> if (a.kind !in setOf("LEVEL", "SYSTEM", "APPROVAL")) snackbar.showSnackbar(a.title) }
        }
        LaunchedEffect(openTarget) {
            if (openTarget != null && container.prefs.configured) {
                nav.navigate(openTarget) { launchSingleTop = true }
                onOpened()
            }
        }
        val entry by nav.currentBackStackEntryAsState()
        val route = entry?.destination?.route?.substringBefore('?')
        Scaffold(
            snackbarHost = { SnackbarHost(snackbar) },
            bottomBar = {
                if (route in TABS.map { it.route }) {
                    NavigationBar {
                        TABS.forEach { t ->
                            NavigationBarItem(
                                selected = route == t.route,
                                onClick = {
                                    nav.navigate(t.route) {
                                        popUpTo("home") { saveState = true }
                                        launchSingleTop = true
                                        restoreState = true
                                    }
                                },
                                icon = { Icon(t.icon, null) },
                                label = { Text(t.label) },
                            )
                        }
                    }
                }
            },
        ) { pad ->
            Column(Modifier.padding(pad)) {
                if (route != "setup") ApprovalBar(nav)
                NavHost(nav, startDestination = start, modifier = Modifier.weight(1f)) {
                    composable("setup") {
                        SetupScreen(onDone = { nav.navigate("home") { popUpTo(nav.graph.id) { inclusive = true } } })
                    }
                    composable("home") { DashboardScreen(nav) }
                    composable("ai") { DecisionsScreen(nav) }
                    composable("trades") { TradesScreen(nav) }
                    composable("news?index={index}", arguments = listOf(navArgument("index") { type = NavType.StringType; nullable = true; defaultValue = null })) { e ->
                        NewsScreen(nav, e.arguments?.getString("index"))
                    }
                    composable("more") { MoreScreen(nav) }
                    composable("index/{code}") { e -> IndexScreen(nav, e.arguments?.getString("code") ?: "NIFTY") }
                    composable("chain/{code}") { e -> ChainScreen(nav, e.arguments?.getString("code") ?: "NIFTY") }
                    composable("packet/{id}", arguments = listOf(navArgument("id") { type = NavType.LongType })) { e -> PacketScreen(nav, e.arguments?.getLong("id") ?: 0L) }
                    composable("trade/{id}", arguments = listOf(navArgument("id") { type = NavType.LongType })) { e -> TradeScreen(nav, e.arguments?.getLong("id") ?: 0L) }
                    composable("global") { GlobalScreen(nav) }
                    composable("performance") { PerformanceScreen(nav) }
                    composable("alerts") { AlertsScreen(nav) }
                    composable("settings") { SettingsScreen(nav) }
                }
            }
        }
    }
}

/** A trade waiting for approval, on every screen, with a countdown. */
@Composable
private fun ApprovalBar(nav: NavController) {
    val app = LocalApp.current
    val act = rememberRunner()
    val proposals by app.proposals.collectAsStateWithLifecycle()
    val t = proposals.values.minByOrNull { it.id } ?: return
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(t.id) {
        while (true) {
            delay(1_000)
            now = System.currentTimeMillis()
        }
    }
    val left = remember(now, t.expiresAt) { secondsLeft(t.expiresAt) }
    if (left <= 0) {
        LaunchedEffect(t.id) { app.forget(t.id) }
        return
    }
    Surface(color = Amber.copy(alpha = 0.16f), shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp)) {
        Column(Modifier.clickable { nav.navigate("trade/${t.id}") }.padding(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Approve? ${t.index} ${actionLabel(t.action).lowercase()}", style = MaterialTheme.typography.titleSmall, color = Amber, modifier = Modifier.weight(1f))
                Text("${left}s", style = MaterialTheme.typography.titleSmall, color = Amber)
            }
            Text("${t.lots} lot(s) ${t.symbol} at up to ₹${num(t.entryLimit)}", style = MaterialTheme.typography.bodyMedium)
            Text("Stop ₹${num(t.stopLoss)} · targets ₹${num(t.target1)} / ₹${num(t.target2)} · ${num(t.confidence, 0)}% · ${t.mode}", color = Muted, style = MaterialTheme.typography.bodySmall)
            Row(Modifier.padding(top = 8.dp)) {
                OutlinedButton(onClick = { act { app.api.reject(t.id); app.forget(t.id) } }, modifier = Modifier.weight(1f)) { Text("Reject") }
                Spacer(Modifier.width(10.dp))
                Button(onClick = { act { app.api.approve(t.id); app.forget(t.id) } }, modifier = Modifier.weight(1f)) { Text("Approve") }
            }
        }
    }
}

@Composable
private fun MoreScreen(nav: NavController) {
    val app = LocalApp.current
    val connected by app.live.connected.collectAsStateWithLifecycle()
    Column {
        TopBar("More", subtitle = if (connected) "Live connection to the server" else "Reconnecting to the server…")
        LazyColumn {
            listOf(
                "global" to "Global markets and FII/DII flows",
                "performance" to "Performance and model scoreboard",
                "alerts" to "Alerts",
                "settings" to "Settings, limits, models, broker login",
            ).forEach { (r, label) ->
                item {
                    Section(onClick = { nav.navigate(r) }) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(label, modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodyLarge)
                            Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, null, tint = if (r == "settings") Up else Muted)
                        }
                    }
                }
            }
        }
    }
}
