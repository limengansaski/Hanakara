package com.hanakara.android.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.hanakara.android.MainViewModel
import com.hanakara.android.UiState

private val LYRIC_SOURCES = listOf(
    "all" to "全部源",
    "netease" to "网易云",
    "qq" to "QQ音乐",
    "kugou" to "酷狗",
    "lrclib" to "LRCLIB"
)

@Composable
fun LyricsScreen(state: UiState, viewModel: MainViewModel, isTablet: Boolean) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        // 多源搜词栏
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            OutlinedTextField(
                value = state.searchQuery,
                onValueChange = { viewModel.updateSearchQuery(it) },
                label = { Text("搜索歌曲（歌名 / 歌手）") },
                singleLine = true,
                modifier = Modifier.weight(1f)
            )
            Button(onClick = { viewModel.searchLyrics() }) {
                Icon(Icons.Default.Search, contentDescription = "搜词")
            }
        }

        LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(LYRIC_SOURCES) { (key, label) ->
                FilterChip(
                    selected = state.searchSource == key,
                    onClick = { viewModel.updateSearchSource(key) },
                    label = { Text(label) }
                )
            }
        }

        if (state.searchResults.isNotEmpty()) {
            Card(modifier = Modifier.fillMaxWidth().heightIn(max = 190.dp)) {
                LazyColumn(modifier = Modifier.padding(8.dp)) {
                    items(state.searchResults) { hit ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable { viewModel.importSearchHit(hit) }
                                .padding(vertical = 8.dp, horizontal = 6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(hit.title, style = MaterialTheme.typography.bodyMedium)
                                Text(
                                    "${hit.artist} · ${hit.sourceLabel} · ${hit.durationText}",
                                    style = MaterialTheme.typography.labelSmall
                                )
                            }
                            Text("导入", color = MaterialTheme.colorScheme.primary)
                        }
                    }
                }
            }
        }

        // 翻译繁简转换工具条
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { viewModel.convertTranslation(toTraditional = false) }) {
                Text("译文转简体")
            }
            OutlinedButton(onClick = { viewModel.convertTranslation(toTraditional = true) }) {
                Text("译文转繁体")
            }
            Spacer(Modifier.weight(1f))
            Button(onClick = { viewModel.saveCurrentLyrics() }) {
                Text("保存歌词")
            }
        }

        // 平板左右分栏，手机上下排布
        if (isTablet) {
            Row(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp)
            ) {
                OutlinedTextField(
                    value = state.originalText,
                    onValueChange = { viewModel.updateOriginalText(it) },
                    label = { Text("日文原文（支持 {汉字|假名}）") },
                    modifier = Modifier.weight(1f).fillMaxSize()
                )
                OutlinedTextField(
                    value = state.translationText,
                    onValueChange = { viewModel.updateTranslationText(it) },
                    label = { Text("中文翻译（可选）") },
                    modifier = Modifier.weight(1f).fillMaxSize()
                )
            }
        } else {
            OutlinedTextField(
                value = state.originalText,
                onValueChange = { viewModel.updateOriginalText(it) },
                label = { Text("日文原文（支持 {汉字|假名}）") },
                modifier = Modifier.weight(1f).fillMaxWidth()
            )
            OutlinedTextField(
                value = state.translationText,
                onValueChange = { viewModel.updateTranslationText(it) },
                label = { Text("中文翻译（可选）") },
                modifier = Modifier.height(140.dp).fillMaxWidth()
            )
        }
    }
}
