package com.hanakara.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.hanakara.android.MainViewModel
import com.hanakara.android.RubyParser
import com.hanakara.android.UiState

@Composable
fun ReadingScreen(state: UiState, viewModel: MainViewModel, isTablet: Boolean) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Button(onClick = { viewModel.annotateLocal() }) {
                Text("离线词表注音")
            }
            OutlinedButton(onClick = { viewModel.annotateOnline() }) {
                Text("AI 在线注音")
            }
            OutlinedButton(onClick = { viewModel.stripRuby() }) {
                Text("清除注音")
            }
        }

        if (isTablet) {
            Row(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp)
            ) {
                OutlinedTextField(
                    value = state.originalText,
                    onValueChange = { viewModel.updateOriginalText(it) },
                    label = { Text("注音源码（{汉字|假名}）") },
                    modifier = Modifier.weight(1f).fillMaxSize()
                )
                RubyPreviewPane(
                    text = state.originalText,
                    modifier = Modifier.weight(1f).fillMaxSize()
                )
            }
        } else {
            RubyPreviewPane(
                text = state.originalText,
                modifier = Modifier.weight(1f).fillMaxWidth()
            )
            OutlinedTextField(
                value = state.originalText,
                onValueChange = { viewModel.updateOriginalText(it) },
                label = { Text("手动微调（{汉字|假名}）") },
                modifier = Modifier.height(170.dp).fillMaxWidth()
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun RubyPreviewPane(text: String, modifier: Modifier = Modifier) {
    val lines = text.lines()
    Card(modifier = modifier) {
        Column(modifier = Modifier.fillMaxSize().padding(12.dp)) {
            Text(
                "振假名实时预览",
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.primary
            )
            Spacer(Modifier.height(8.dp))
            LazyColumn(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                items(lines) { line ->
                    if (line.isBlank()) {
                        Spacer(Modifier.height(6.dp))
                    } else {
                        val segments = RubyParser.parseLine(line)
                        FlowRow(
                            horizontalArrangement = Arrangement.Start,
                            verticalArrangement = Arrangement.Bottom
                        ) {
                            segments.forEach { seg ->
                                Column(
                                    horizontalAlignment = Alignment.CenterHorizontally,
                                    modifier = Modifier.padding(horizontal = 1.dp)
                                ) {
                                    Text(
                                        text = seg.ruby.orEmpty(),
                                        fontSize = 10.sp,
                                        lineHeight = 12.sp,
                                        color = MaterialTheme.colorScheme.primary
                                    )
                                    Text(
                                        text = seg.base,
                                        fontSize = 18.sp,
                                        lineHeight = 22.sp
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
