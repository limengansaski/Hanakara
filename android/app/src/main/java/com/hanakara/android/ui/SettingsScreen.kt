package com.hanakara.android.ui

import android.os.Build
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.hanakara.android.MainViewModel
import com.hanakara.android.UiState

@Composable
fun SettingsScreen(state: UiState, viewModel: MainViewModel) {
    var baseUrl by remember(state.apiBaseUrl) { mutableStateOf(state.apiBaseUrl) }
    var model by remember(state.apiModel) { mutableStateOf(state.apiModel) }
    var apiKey by remember(state.apiKey) { mutableStateOf(state.apiKey) }

    val socModel = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
        Build.SOC_MODEL
    } else {
        Build.HARDWARE
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp)
    ) {
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(14.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Text("在线 AI 注音接口（OpenAI 兼容）", style = MaterialTheme.typography.titleMedium)
                OutlinedTextField(
                    value = baseUrl,
                    onValueChange = { baseUrl = it },
                    label = { Text("Base URL") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                OutlinedTextField(
                    value = model,
                    onValueChange = { model = it },
                    label = { Text("Model") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                OutlinedTextField(
                    value = apiKey,
                    onValueChange = { apiKey = it },
                    label = { Text("API Key") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                Button(onClick = { viewModel.saveApiSettings(baseUrl, model, apiKey) }) {
                    Text("保存接口配置")
                }
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(14.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                Text("本机硬件探测（用于后续 NPU / 硬编适配）", style = MaterialTheme.typography.titleMedium)
                Spacer(Modifier.height(4.dp))
                Text("设备型号：${Build.MANUFACTURER} ${Build.MODEL}")
                Text("芯片平台：$socModel")
                Text("Android 版本：Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT})")
                Text("指令集：${Build.SUPPORTED_ABIS.joinToString(", ")}")
            }
        }

        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(14.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                Text("Android 移植进度", style = MaterialTheme.typography.titleMedium)
                Text("✅ Phase 0：core/ 核心去 Qt 解耦 + Chaquopy 桥接")
                Text("✅ Phase 1：工程管理 + 多源搜词 + 离线/AI 注音 + 手机/平板自适应")
                Text("⏳ Phase 2：触控波形时轴编辑器 + 试听")
                Text("⏳ Phase 3：FFmpeg + libass + MediaCodec 硬编导出")
                Text("⏳ Phase 4：aegisub-cli ARM64 模板展开")
                Text("⏳ Phase 5：高通 QNN / 天玑 NNAPI 端侧 NPU 自动打轴")
            }
        }
    }
}
