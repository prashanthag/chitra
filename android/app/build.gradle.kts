import org.gradle.testing.jacoco.plugins.JacocoTaskExtension

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
    jacoco
}

android {
    namespace = "com.buildapp.photos"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.buildapp.photos"
        minSdk = 24
        targetSdk = 34
        versionCode = 21
        versionName = "0.21"
        // Launch-extra test hooks (data/DebugHooks.kt): only in the E2E build.
        // A resource, not a BuildConfig field: that would add generated Java,
        // and the javac step needs a full JDK (jlink) this build otherwise doesn't.
        resValue("bool", "e2e_hooks", (project.findProperty("e2eHooks") == "true").toString())
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
        debug {
            // JaCoCo for the JVM unit tests: createDebugUnitTestCoverageReport.
            enableUnitTestCoverage = true
        }
    }

    buildFeatures {
        compose = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }

    testOptions {
        // Pure-Kotlin logic (BackupPlanner, Urls) runs on the JVM; Android
        // framework calls, if any leak in, return defaults instead of throwing.
        unitTests.isReturnDefaultValues = true
        // Robolectric tests read the app's resources and manifest.
        unitTests.isIncludeAndroidResources = true
        unitTests.all {
            // Server responses recorded by the server test suite (contract tests).
            it.systemProperty("contracts.dir", rootProject.file("../contracts").absolutePath)
        }
    }
}

// Robolectric runs app code through its own class loader. JaCoCo records it
// only with the jacoco plugin applied (above) and these two settings;
// without them Uploader, the ledger and the settings store showed 0%
// although their tests run them.
tasks.withType<Test>().configureEach {
    extensions.findByType(JacocoTaskExtension::class.java)?.apply {
        isIncludeNoLocationClasses = true
        excludes = listOf("jdk.internal.*")
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.09.00")
    implementation(composeBom)

    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.5")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.5")
    implementation("androidx.activity:activity-compose:1.9.2")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.datastore:datastore-preferences:1.1.1")

    implementation("com.squareup.retrofit2:retrofit:2.11.0")
    implementation("com.squareup.retrofit2:converter-kotlinx-serialization:2.11.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.squareup.okhttp3:logging-interceptor:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")

    implementation("io.coil-kt:coil-compose:2.7.0")
    implementation("io.coil-kt:coil-video:2.7.0")

    implementation("androidx.media3:media3-exoplayer:1.4.1")
    implementation("androidx.media3:media3-ui:1.4.1")

    implementation("org.osmdroid:osmdroid-android:6.1.20")
    implementation("androidx.work:work-runtime-ktx:2.9.1")

    debugImplementation("androidx.compose.ui:ui-tooling")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.13")
    testImplementation("androidx.test:core:1.6.1")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.8.1")
}
