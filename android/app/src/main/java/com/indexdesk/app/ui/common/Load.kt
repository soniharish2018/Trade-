package com.indexdesk.app.ui.common

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewModelScope
import com.indexdesk.app.data.ApiException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

sealed interface Ui<out T> {
    data object Loading : Ui<Nothing>
    data class Ready<T>(val data: T) : Ui<T>
    data class Failed(val message: String) : Ui<Nothing>
}

/** Loads one thing from the server and keeps it fresh. A failed refresh keeps the last good data on screen. */
class Loader<T>(private val fetch: suspend () -> T) : ViewModel() {
    private val _state = MutableStateFlow<Ui<T>>(Ui.Loading)
    val state: StateFlow<Ui<T>> = _state
    var refreshing by mutableStateOf(false)
        private set
    var lastError by mutableStateOf<String?>(null)
        private set
    private var job: Job? = null

    init {
        refresh()
    }

    fun refresh() {
        if (job?.isActive == true) return
        job = viewModelScope.launch {
            refreshing = true
            try {
                _state.value = Ui.Ready(fetch())
                lastError = null
            } catch (e: ApiException) {
                lastError = e.message
                if (_state.value !is Ui.Ready) _state.value = Ui.Failed(e.message ?: "Something went wrong")
            } catch (e: Exception) {
                lastError = e.message
                if (_state.value !is Ui.Ready) _state.value = Ui.Failed("Unexpected reply from the server: ${e.message}")
            } finally {
                refreshing = false
            }
        }
    }

    /** Change the data in place, for live updates. */
    fun update(f: (T) -> T) {
        val s = _state.value
        if (s is Ui.Ready) _state.value = Ui.Ready(f(s.data))
    }

    val data: T? get() = (_state.value as? Ui.Ready<T>)?.data
}

@Composable
fun <T> Content(state: Ui<T>, onRetry: () -> Unit, body: @Composable (T) -> Unit) {
    when (state) {
        is Ui.Loading -> Loading()
        is Ui.Failed -> Failed(state.message, onRetry)
        is Ui.Ready -> body(state.data)
    }
}

/** Run `tick` every `ms` while the screen is visible. */
@Composable
fun Every(ms: Long, tick: () -> Unit) {
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(lifecycle, ms) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                delay(ms)
                tick()
            }
        }
    }
}
