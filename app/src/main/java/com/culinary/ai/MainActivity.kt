package com.culinary.ai

import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.os.Bundle
import android.view.Gravity
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.TextView
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

class MainActivity : Activity() {
    private var web: WebView? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val label = TextView(this)
        label.text = "Culinary AI\n\nЗагрузка базы рецептов…\nПри первом запуске это может занять до минуты."
        label.textSize = 18f
        label.gravity = Gravity.CENTER
        label.setPadding(48, 48, 48, 48)
        setContentView(label)

        // Тяжёлую работу (копирование файлов, запуск Python, загрузка базы) делаем не в главном потоке
        Thread {
            try {
                val appDir = File(filesDir, "app")
                copyProject(appDir)
                if (!Python.isStarted()) Python.start(AndroidPlatform(this))
                val port = Python.getInstance().getModule("android_entry")
                    .callAttr("start", appDir.absolutePath).toInt()
                runOnUiThread { showWeb(port) }
            } catch (e: Throwable) {
                runOnUiThread { label.text = "Не удалось запустить приложение:\n\n${e.message}" }
            }
        }.start()
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun showWeb(port: Int) {
        val view = WebView(this)
        view.settings.javaScriptEnabled = true
        view.settings.domStorageEnabled = true // здесь запоминаются выбранные диеты
        view.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest): Boolean {
                if (r.url.host == "127.0.0.1") return false
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, r.url))
                } catch (e: ActivityNotFoundException) {
                }
                return true
            }
        }
        web = view
        setContentView(view)
        view.loadUrl("http://127.0.0.1:$port/")
    }

    /** Копирует файлы проекта из assets в память приложения (там их видит Python и можно писать кеш). */
    private fun copyProject(dest: File) {
        val stamp = packageManager.getPackageInfo(packageName, 0).lastUpdateTime.toString()
        val marker = File(dest, ".copied")
        if (marker.exists() && marker.readText() == stamp) return
        copyAsset("culinary", dest)
        marker.writeText(stamp)
    }

    private fun copyAsset(path: String, dest: File) {
        val children = assets.list(path) ?: emptyArray()
        if (children.isEmpty()) {
            dest.parentFile?.mkdirs()
            assets.open(path).use { input -> dest.outputStream().use { input.copyTo(it) } }
        } else {
            dest.mkdirs()
            for (c in children) copyAsset("$path/$c", File(dest, c))
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val v = web
        if (v != null && v.canGoBack()) v.goBack() else super.onBackPressed()
    }
}
