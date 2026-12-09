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
 * Flow: (1) overlay permission via system settings, (2) MediaProjection
 * consent dialog (system-captured screenshot, no root), (3) start
 * CaptureService + OverlayService. The python runtime (Chaquopy) boots here
 * so the first analysis tick is warm.
 */
class MainActivity : Activity() {

    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }

        val layout = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        status = TextView(this).apply { text = "poker advisor — permissions needed" }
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
        status.text = "overlay: ${if (overlay) "OK" else "missing"}  —  capture: ask once per session"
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
        }
    }

    private fun startServices() {
        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "overlay permission first", Toast.LENGTH_SHORT).show()
            return
        }
        if (CaptureService.projectionResultData == null) {
            Toast.makeText(this, "capture permission first", Toast.LENGTH_SHORT).show()
            return
        }
        val cap = Intent(this, CaptureService::class.java)
        val ov = Intent(this, OverlayService::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(cap)
            startForegroundService(ov)
        } else {
            startService(cap)
            startService(ov)
        }
        Toast.makeText(this, "advisor running — open your poker client", Toast.LENGTH_LONG).show()
    }

    companion object {
        private const val REQ_PROJECTION = 4242
    }
}
