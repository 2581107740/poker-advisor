package com.pokeradvisor.app

import android.app.Activity
import android.content.Intent
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform

/**
 * Permission onboarding + service launcher.
 *
 * The overlay starts INDEPENDENTLY of capture so the user can immediately
 * see the floating card and its self-reported status — no adb needed to
 * tell whether the overlay service is even alive. Capture starts only
 * after projection consent, and its failures surface on the overlay text
 * instead of crashing the process.
 */
class MainActivity : Activity() {

    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        try {
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(this))
            }
        } catch (t: Throwable) {
            // Even if python boot fails, still show UI so user can report it.
        }

        val layout = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        status = TextView(this).apply { text = "poker advisor" }
        val btnOverlay = Button(this).apply {
            text = "1. grant overlay permission"
            setOnClickListener { requestOverlayPermission() }
        }
        val btnCapture = Button(this).apply {
            text = "2. grant screen capture"
            setOnClickListener { requestProjection() }
        }
        val btnStart = Button(this).apply {
            text = "3. start advisor"
            setOnClickListener { startServices() }
        }
        layout.addView(status)
        layout.addView(btnOverlay)
        layout.addView(btnCapture)
        layout.addView(btnStart)
        setContentView(layout)
        refreshStatus()
    }

    override fun onResume() {
        super.onResume()
        refreshStatus()
    }

    private fun refreshStatus() {
        val overlay = Settings.canDrawOverlays(this)
        val cap = CaptureService.projectionResultData != null
        status.text = "overlay: ${if (overlay) "OK" else "missing"}   capture: ${if (cap) "OK" else "missing"}"
    }

    private fun requestOverlayPermission() {
        val intent = Intent(
            Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
            Uri.parse("package:$packageName")
        )
        startActivity(intent)
    }

    private fun requestProjection() {
        val mpm = getSystemService(MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        startActivityForResult(mpm.createScreenCaptureIntent(), REQ_PROJECTION)
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQ_PROJECTION) {
            if (resultCode == RESULT_OK && data != null) {
                CaptureService.projectionResultCode = resultCode
                CaptureService.projectionResultData = data
                Toast.makeText(this, "capture granted", Toast.LENGTH_SHORT).show()
            } else {
                Toast.makeText(this, "capture denied", Toast.LENGTH_SHORT).show()
            }
            refreshStatus()
        }
    }

    private fun startServices() {
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "grant overlay permission first", Toast.LENGTH_SHORT).show()
            return
        }
        // Overlay first — independent, must appear even if capture later fails.
        startSvc(Intent(this, OverlayService::class.java))
        OverlayBus.post("overlay up — waiting for capture…")

        if (CaptureService.projectionResultData == null) {
            OverlayBus.post("need step2: grant screen capture")
            Toast.makeText(this, "now grant screen capture (step2), then start again", Toast.LENGTH_LONG).show()
            return
        }
        startSvc(Intent(this, CaptureService::class.java))
        Toast.makeText(this, "advisor running — open your poker client", Toast.LENGTH_LONG).show()
    }

    private fun startSvc(intent: Intent) {
        try {
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(intent) else startService(intent)
        } catch (t: Throwable) {
            OverlayBus.post("svc start err: ${t.javaClass.simpleName}")
        }
    }

    companion object {
        private const val REQ_PROJECTION = 4242
    }
}
