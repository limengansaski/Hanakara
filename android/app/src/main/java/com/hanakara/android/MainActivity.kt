package com.hanakara.android

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.lifecycle.viewmodel.compose.viewModel
import com.hanakara.android.ui.HanakaraMainScreen
import com.hanakara.android.ui.HanakaraTheme

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            HanakaraTheme {
                val vm: MainViewModel = viewModel()
                HanakaraMainScreen(viewModel = vm)
            }
        }
    }
}
