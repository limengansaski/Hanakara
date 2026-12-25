package com.hanakara.android

import android.content.Context
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

class BridgeClient(private val context: Context) {

    @Volatile
    private var initialized = false

    private fun module(): PyObject {
        val py = Python.getInstance()
        return py.getModule("core.android_bridge")
    }

    private fun ensureInit() {
        if (initialized) return
        synchronized(this) {
            if (initialized) return
            val dataDir = File(context.filesDir, "hanakara_data").apply { mkdirs() }
            val py = Python.getInstance()
            val mod = py.getModule("core.android_bridge")
            val modFile = mod["__file__"]?.toString().orEmpty()
            val resDir = if (modFile.isNotEmpty()) {
                File(File(modFile).parentFile?.parentFile, "resources").absolutePath
            } else {
                ""
            }
            val raw = mod.callAttr("init_android", dataDir.absolutePath, resDir).toString()
            unwrap(raw)
            initialized = true
        }
    }

    private fun unwrap(rawJson: String): JSONObject {
        val obj = JSONObject(rawJson)
        if (!obj.optBoolean("ok", false)) {
            throw IllegalStateException(obj.optString("error", "未知错误"))
        }
        return obj
    }

    suspend fun initInfo(): String = withContext(Dispatchers.IO) {
        ensureInit()
        val dataDir = File(context.filesDir, "hanakara_data")
        val mod = module()
        val modFile = mod["__file__"]?.toString().orEmpty()
        val resDir = if (modFile.isNotEmpty()) {
            File(File(modFile).parentFile?.parentFile, "resources").absolutePath
        } else {
            ""
        }
        val obj = unwrap(mod.callAttr("init_android", dataDir.absolutePath, resDir).toString())
        val reading = obj.getJSONObject("data").optJSONObject("reading_status")
        val lightCount = reading?.optInt("light", 0) ?: 0
        "内置 JMdict 词表已就绪（$lightCount 词条）"
    }

    suspend fun listProjects(): List<ProjectSummary> = withContext(Dispatchers.IO) {
        ensureInit()
        val obj = unwrap(module().callAttr("list_projects").toString())
        val arr = obj.getJSONArray("data")
        List(arr.length()) { i ->
            val it = arr.getJSONObject(i)
            ProjectSummary(
                id = it.optString("id"),
                title = it.optString("title", "未命名"),
                artist = it.optString("artist"),
                album = it.optString("album"),
                updated = it.optDouble("updated", 0.0),
                lineCount = it.optInt("line_count", 0),
                rubyCount = it.optInt("ruby_count", 0)
            )
        }
    }

    suspend fun createProject(title: String, artist: String, album: String): ProjectDetail =
        withContext(Dispatchers.IO) {
            ensureInit()
            val obj = unwrap(
                module().callAttr("create_project", title, artist, album).toString()
            )
            parseProjectDetail(obj.getJSONObject("data"))
        }

    suspend fun loadProject(pid: String): ProjectDetail = withContext(Dispatchers.IO) {
        ensureInit()
        val obj = unwrap(module().callAttr("load_project", pid).toString())
        parseProjectDetail(obj.getJSONObject("data"))
    }

    suspend fun saveLyrics(
        pid: String,
        pageIndex: Int,
        original: String,
        translation: String
    ): Pair<Int, Int> = withContext(Dispatchers.IO) {
        ensureInit()
        val obj = unwrap(
            module().callAttr("save_lyrics", pid, pageIndex, original, translation, "").toString()
        )
        val data = obj.getJSONObject("data")
        Pair(data.optInt("line_count", 0), data.optInt("ruby_count", 0))
    }

    suspend fun deleteProject(pid: String) = withContext(Dispatchers.IO) {
        ensureInit()
        unwrap(module().callAttr("delete_project", pid).toString())
    }

    suspend fun searchLyrics(keyword: String, source: String = "all"): List<LyricSearchHit> =
        withContext(Dispatchers.IO) {
            ensureInit()
            val obj = unwrap(module().callAttr("search_lyrics", keyword, source).toString())
            val arr = obj.getJSONObject("data").optJSONArray("results") ?: JSONArray()
            List(arr.length()) { i ->
                val it = arr.getJSONObject(i)
                LyricSearchHit(
                    source = it.optString("source"),
                    sourceLabel = it.optString("source_label"),
                    songId = it.optString("song_id"),
                    title = it.optString("title"),
                    artist = it.optString("artist"),
                    album = it.optString("album"),
                    durationText = it.optString("duration_text", "--:--"),
                    rawJson = it.toString()
                )
            }
        }

    suspend fun fetchLyrics(hit: LyricSearchHit): FetchedLyrics = withContext(Dispatchers.IO) {
        ensureInit()
        val obj = unwrap(module().callAttr("fetch_lyrics", hit.rawJson).toString())
        val data = obj.getJSONObject("data")
        FetchedLyrics(
            title = data.optString("title"),
            artist = data.optString("artist"),
            album = data.optString("album"),
            sourceLabel = data.optString("source_label"),
            original = data.optString("original"),
            translation = data.optString("translation"),
            verbatimCount = data.optInt("verbatim_count", 0)
        )
    }

    suspend fun annotateLocal(text: String): Pair<String, Int> = withContext(Dispatchers.IO) {
        ensureInit()
        val obj = unwrap(module().callAttr("annotate_local", text).toString())
        val data = obj.getJSONObject("data")
        Pair(data.optString("text"), data.optInt("ruby_count", 0))
    }

    suspend fun annotateOnline(
        text: String,
        reference: String,
        baseUrl: String,
        model: String,
        apiKey: String
    ): Pair<String, Int> = withContext(Dispatchers.IO) {
        ensureInit()
        val obj = unwrap(
            module().callAttr("annotate_online", text, reference, baseUrl, model, apiKey).toString()
        )
        val data = obj.getJSONObject("data")
        Pair(data.optString("text"), data.optInt("ruby_count", 0))
    }

    suspend fun stripRuby(text: String): String = withContext(Dispatchers.IO) {
        ensureInit()
        val obj = unwrap(module().callAttr("strip_ruby", text).toString())
        obj.getJSONObject("data").optString("text")
    }

    suspend fun convertChinese(text: String, toTraditional: Boolean): String =
        withContext(Dispatchers.IO) {
            ensureInit()
            val obj = unwrap(
                module().callAttr("convert_chinese", text, toTraditional).toString()
            )
            obj.getJSONObject("data").optString("text")
        }

    private fun parseProjectDetail(data: JSONObject): ProjectDetail {
        val pagesArr = data.optJSONArray("pages") ?: JSONArray()
        val pages = List(pagesArr.length()) { i ->
            val pg = pagesArr.getJSONObject(i)
            LyricPage(
                name = pg.optString("name", "主词"),
                original = pg.optString("original"),
                translation = pg.optString("translation"),
                combined = pg.optString("combined"),
                rubyCount = pg.optInt("ruby_count", 0)
            )
        }
        return ProjectDetail(
            id = data.optString("id"),
            title = data.optString("title", "未命名"),
            artist = data.optString("artist"),
            album = data.optString("album"),
            pages = pages.ifEmpty { listOf(LyricPage("主词", "", "", "", 0)) }
        )
    }
}
