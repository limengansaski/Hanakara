plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

val syncHanakaraCore by tasks.registering(Copy::class) {
    val repoRoot = rootProject.projectDir.parentFile
    into(layout.projectDirectory.dir("src/main/python"))
    from(File(repoRoot, "core")) {
        into("core")
        include("*.py")
    }
    from(File(repoRoot, "resources")) {
        into("resources")
        include("dict_light.json.gz", "sample_ja.txt")
    }
}

tasks.named("preBuild") {
    dependsOn(syncHanakaraCore)
}

tasks.matching { it.name.startsWith("merge") && it.name.endsWith("PythonSources") }.configureEach {
    dependsOn(syncHanakaraCore)
}

android {
    namespace = "com.hanakara.android"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.hanakara.android"
        minSdk = 28
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0-phase1"

        ndk {
            // 覆盖骁龙 8 Elite Gen 5 / 天玑 9400+ / 骁龙 8s Gen 4
            abiFilters += listOf("arm64-v8a")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
    }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        pip {
            install("opencc-python-reimplemented==0.1.7")
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.10.01")
    implementation(composeBom)

    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.activity:activity-compose:1.9.3")

    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
}
