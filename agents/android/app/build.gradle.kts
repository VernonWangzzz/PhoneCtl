plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val releaseStorePath = project.findProperty("phonectlStoreFile") as String?

android {
    namespace = "io.phonectl.agent"
    compileSdk = 36

    defaultConfig {
        val appId = (project.findProperty("phonectlAppId") as String?) ?: "io.phonectl.agent"
        val appName = (project.findProperty("phonectlAppName") as String?) ?: "phone-ctl Agent"
        val verName = (project.findProperty("phonectlVersionName") as String?) ?: "0.1.0"
        val verCode = (project.findProperty("phonectlVersionCode") as String?)?.toIntOrNull() ?: 1
        applicationId = appId
        minSdk = 26
        targetSdk = 36
        versionCode = verCode
        versionName = verName
        resValue("string", "app_name", appName)
        val ws = (project.findProperty("phonectlWsUrl") as String?) ?: "ws://127.0.0.1:8840/agent/v2/ws"
        val tok = (project.findProperty("phonectlToken") as String?) ?: ""
        val scriptKey = (project.findProperty("phonectlScriptKey") as String?) ?: ""
        buildConfigField("String", "PHONECTL_WS_URL", "\"$ws\"")
        buildConfigField("String", "PHONECTL_TOKEN", "\"$tok\"")
        buildConfigField("String", "PHONECTL_SCRIPT_KEY", "\"$scriptKey\"")
    }
    buildFeatures {
        buildConfig = true
    }
    signingConfigs {
        if (releaseStorePath != null) {
            create("phonectl") {
                storeFile = file(releaseStorePath)
                storePassword = (project.findProperty("phonectlStorePassword") as String?) ?: ""
                keyAlias = (project.findProperty("phonectlKeyAlias") as String?) ?: "phonectl"
                keyPassword = (project.findProperty("phonectlKeyPassword") as String?) ?: ""
            }
        }
    }
    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            if (releaseStorePath != null) signingConfig = signingConfigs.getByName("phonectl")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

dependencies {
    implementation("org.mozilla:rhino:1.7.15")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
