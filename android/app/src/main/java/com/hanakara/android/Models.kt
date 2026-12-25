package com.hanakara.android

enum class AppTab(val label: String) {
    PROJECTS("工程"),
    LYRICS("① 歌词"),
    READING("② 注音"),
    SETTINGS("设置")
}

data class ProjectSummary(
    val id: String,
    val title: String,
    val artist: String,
    val album: String,
    val updated: Double,
    val lineCount: Int,
    val rubyCount: Int
)

data class LyricPage(
    val name: String,
    val original: String,
    val translation: String,
    val combined: String,
    val rubyCount: Int
)

data class ProjectDetail(
    val id: String,
    val title: String,
    val artist: String,
    val album: String,
    val pages: List<LyricPage>
)

data class LyricSearchHit(
    val source: String,
    val sourceLabel: String,
    val songId: String,
    val title: String,
    val artist: String,
    val album: String,
    val durationText: String,
    val rawJson: String
)

data class FetchedLyrics(
    val title: String,
    val artist: String,
    val album: String,
    val sourceLabel: String,
    val original: String,
    val translation: String,
    val verbatimCount: Int
)

data class RubySegment(
    val base: String,
    val ruby: String? = null
)

object RubyParser {
    private val pattern = Regex("""\{([^|{}]+)\|([^{}]+)\}""")

    fun parseLine(line: String): List<RubySegment> {
        val out = mutableListOf<RubySegment>()
        var cursor = 0
        for (match in pattern.findAll(line)) {
            if (match.range.first > cursor) {
                out.add(RubySegment(line.substring(cursor, match.range.first)))
            }
            out.add(RubySegment(match.groupValues[1], match.groupValues[2]))
            cursor = match.range.last + 1
        }
        if (cursor < line.length) {
            out.add(RubySegment(line.substring(cursor)))
        }
        return out
    }
}
