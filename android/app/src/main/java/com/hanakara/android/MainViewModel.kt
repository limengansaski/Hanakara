package com.hanakara.android

import android.app.Application
import android.content.Context
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class UiState(
    val activeTab: AppTab = AppTab.PROJECTS,
    val loading: Boolean = false,
    val statusBanner: String = "正在初始化 Hanakara 核心...",
    val message: String? = null,
    val projects: List<ProjectSummary> = emptyList(),
    val currentProject: ProjectDetail? = null,
    val originalText: String = "",
    val translationText: String = "",
    val rubyCount: Int = 0,
    val searchQuery: String = "",
    val searchSource: String = "all",
    val searchResults: List<LyricSearchHit> = emptyList(),
    val apiBaseUrl: String = "https://api.openai.com/v1",
    val apiModel: String = "gpt-4o-mini",
    val apiKey: String = ""
)

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val bridge = BridgeClient(app.applicationContext)
    private val prefs = app.getSharedPreferences("hanakara_prefs", Context.MODE_PRIVATE)

    private val _state = MutableStateFlow(
        UiState(
            apiBaseUrl = prefs.getString("api_base_url", "https://api.openai.com/v1").orEmpty(),
            apiModel = prefs.getString("api_model", "gpt-4o-mini").orEmpty(),
            apiKey = prefs.getString("api_key", "").orEmpty()
        )
    )
    val state: StateFlow<UiState> = _state.asStateFlow()

    init {
        bootstrap()
    }

    private fun bootstrap() {
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching {
                val info = bridge.initInfo()
                val list = bridge.listProjects()
                Pair(info, list)
            }.onSuccess { (info, list) ->
                _state.update {
                    it.copy(
                        loading = false,
                        statusBanner = info,
                        projects = list
                    )
                }
            }.onFailure { err ->
                _state.update {
                    it.copy(
                        loading = false,
                        statusBanner = "初始化失败: ${err.message}",
                        message = err.message
                    )
                }
            }
        }
    }

    fun selectTab(tab: AppTab) {
        _state.update { it.copy(activeTab = tab) }
    }

    fun clearMessage() {
        _state.update { it.copy(message = null) }
    }

    fun refreshProjects() {
        viewModelScope.launch {
            runCatching { bridge.listProjects() }
                .onSuccess { list -> _state.update { it.copy(projects = list) } }
                .onFailure { err -> _state.update { it.copy(message = "读取工程失败: ${err.message}") } }
        }
    }

    fun createProject(title: String, artist: String, album: String) {
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching { bridge.createProject(title, artist, album) }
                .onSuccess { detail ->
                    val page = detail.pages.first()
                    _state.update {
                        it.copy(
                            loading = false,
                            currentProject = detail,
                            originalText = page.original,
                            translationText = page.translation,
                            rubyCount = page.rubyCount,
                            activeTab = AppTab.LYRICS,
                            message = "已创建工程「${detail.title}」"
                        )
                    }
                    refreshProjects()
                }
                .onFailure { err ->
                    _state.update { it.copy(loading = false, message = "创建失败: ${err.message}") }
                }
        }
    }

    fun openProject(pid: String) {
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching { bridge.loadProject(pid) }
                .onSuccess { detail ->
                    val page = detail.pages.first()
                    _state.update {
                        it.copy(
                            loading = false,
                            currentProject = detail,
                            originalText = page.original,
                            translationText = page.translation,
                            rubyCount = page.rubyCount,
                            activeTab = AppTab.LYRICS
                        )
                    }
                }
                .onFailure { err ->
                    _state.update { it.copy(loading = false, message = "打开失败: ${err.message}") }
                }
        }
    }

    fun deleteProject(pid: String) {
        viewModelScope.launch {
            runCatching { bridge.deleteProject(pid) }
                .onSuccess {
                    _state.update { st ->
                        val cleared = if (st.currentProject?.id == pid) null else st.currentProject
                        st.copy(
                            currentProject = cleared,
                            originalText = if (cleared == null) "" else st.originalText,
                            translationText = if (cleared == null) "" else st.translationText,
                            message = "工程已删除"
                        )
                    }
                    refreshProjects()
                }
                .onFailure { err -> _state.update { it.copy(message = "删除失败: ${err.message}") } }
        }
    }

    fun updateOriginalText(text: String) {
        _state.update { it.copy(originalText = text) }
    }

    fun updateTranslationText(text: String) {
        _state.update { it.copy(translationText = text) }
    }

    fun saveCurrentLyrics() {
        val proj = _state.value.currentProject
        if (proj == null) {
            _state.update { it.copy(message = "请先在「工程」页新建或打开一个工程") }
            return
        }
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching {
                bridge.saveLyrics(proj.id, 0, _state.value.originalText, _state.value.translationText)
            }.onSuccess { (lines, rubies) ->
                _state.update {
                    it.copy(
                        loading = false,
                        rubyCount = rubies,
                        message = "已保存（$lines 行 / $rubies 处注音）"
                    )
                }
                refreshProjects()
            }.onFailure { err ->
                _state.update { it.copy(loading = false, message = "保存失败: ${err.message}") }
            }
        }
    }

    fun updateSearchQuery(query: String) {
        _state.update { it.copy(searchQuery = query) }
    }

    fun updateSearchSource(source: String) {
        _state.update { it.copy(searchSource = source) }
    }

    fun searchLyrics() {
        val q = _state.value.searchQuery.trim()
        if (q.isEmpty()) return
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching { bridge.searchLyrics(q, _state.value.searchSource) }
                .onSuccess { hits ->
                    _state.update {
                        it.copy(
                            loading = false,
                            searchResults = hits,
                            message = if (hits.isEmpty()) "未找到匹配歌词" else "找到 ${hits.size} 条结果"
                        )
                    }
                }
                .onFailure { err ->
                    _state.update { it.copy(loading = false, message = "搜词失败: ${err.message}") }
                }
        }
    }

    fun importSearchHit(hit: LyricSearchHit) {
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching { bridge.fetchLyrics(hit) }
                .onSuccess { fetched ->
                    _state.update {
                        it.copy(
                            loading = false,
                            originalText = fetched.original,
                            translationText = fetched.translation,
                            message = "已导入「${fetched.title}」(${fetched.sourceLabel})"
                        )
                    }
                }
                .onFailure { err ->
                    _state.update { it.copy(loading = false, message = "导入失败: ${err.message}") }
                }
        }
    }

    fun convertTranslation(toTraditional: Boolean) {
        val text = _state.value.translationText
        if (text.isBlank()) return
        viewModelScope.launch {
            runCatching { bridge.convertChinese(text, toTraditional) }
                .onSuccess { converted ->
                    _state.update {
                        it.copy(
                            translationText = converted,
                            message = if (toTraditional) "翻译已转为繁体" else "翻译已转为简体"
                        )
                    }
                }
                .onFailure { err -> _state.update { it.copy(message = "转换失败: ${err.message}") } }
        }
    }

    fun annotateLocal() {
        val src = _state.value.originalText
        if (src.isBlank()) {
            _state.update { it.copy(message = "请先在「① 歌词」页输入或导入日语歌词") }
            return
        }
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching { bridge.annotateLocal(src) }
                .onSuccess { (annotated, count) ->
                    _state.update {
                        it.copy(
                            loading = false,
                            originalText = annotated,
                            rubyCount = count,
                            message = "本地词表注音完成（共 $count 处注音）"
                        )
                    }
                }
                .onFailure { err ->
                    _state.update { it.copy(loading = false, message = "注音失败: ${err.message}") }
                }
        }
    }

    fun annotateOnline() {
        val st = _state.value
        if (st.originalText.isBlank()) {
            _state.update { it.copy(message = "请先输入或导入日语歌词") }
            return
        }
        if (st.apiKey.isBlank()) {
            _state.update { it.copy(message = "请先在「设置」页填写 OpenAI 兼容 API Key") }
            return
        }
        viewModelScope.launch {
            _state.update { it.copy(loading = true) }
            runCatching {
                bridge.annotateOnline(
                    text = st.originalText,
                    reference = "",
                    baseUrl = st.apiBaseUrl,
                    model = st.apiModel,
                    apiKey = st.apiKey
                )
            }.onSuccess { (annotated, count) ->
                _state.update {
                    it.copy(
                        loading = false,
                        originalText = annotated,
                        rubyCount = count,
                        message = "在线 AI 注音完成（共 $count 处注音）"
                    )
                }
            }.onFailure { err ->
                _state.update { it.copy(loading = false, message = "在线注音失败: ${err.message}") }
            }
        }
    }

    fun stripRuby() {
        val src = _state.value.originalText
        if (src.isBlank()) return
        viewModelScope.launch {
            runCatching { bridge.stripRuby(src) }
                .onSuccess { plain ->
                    _state.update {
                        it.copy(originalText = plain, rubyCount = 0, message = "已清除全部注音")
                    }
                }
                .onFailure { err -> _state.update { it.copy(message = "清除失败: ${err.message}") } }
        }
    }

    fun saveApiSettings(baseUrl: String, model: String, apiKey: String) {
        prefs.edit()
            .putString("api_base_url", baseUrl.trim())
            .putString("api_model", model.trim())
            .putString("api_key", apiKey.trim())
            .apply()
        _state.update {
            it.copy(
                apiBaseUrl = baseUrl.trim(),
                apiModel = model.trim(),
                apiKey = apiKey.trim(),
                message = "在线注音配置已保存"
            )
        }
    }
}
