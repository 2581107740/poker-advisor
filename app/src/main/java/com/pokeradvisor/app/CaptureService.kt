package com.pokeradvisor.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.util.DisplayMetrics
import android.util.Log
import android.view.WindowManager
import com.chaquo.python.Python
import java.nio.ByteBuffer

/**
 * MediaProjection -> ImageReader -> RGBA bytes -> python vision+engine.
 *
 * Hardened v2: (a) runs a python self-test on a baked real frame BEFORE live
 * capture so a broken pipeline surfaces on the overlay even with no table;
 * (b) counts frames and reports "no frame" explicitly instead of leaving the
 * overlay stuck on a stale status; (c) never overwrites an error with a
 * generic "capture running" message; (d) every failure is posted to the
 * overlay, so field diagnosis needs no adb.
 */
class CaptureService : Service() {

    private var projection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var worker: Handler? = null
    private var workerThread: HandlerThread? = null
    @Volatile private var busy = false
    @Volatile private var frames = 0
    @Volatile private var errCount = 0
    @Volatile private var lastErr = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        startForeground(NOTIF_ID, buildNotification())
        workerThread = HandlerThread("advisor-worker").also { it.start() }
        worker = Handler(workerThread!!.looper)
        runSelfTest()
    }

    private fun runSelfTest() {
        worker?.post {
            try {
                val py = Python.getInstance()
                val bridge = py.getModule("advisor_bridge")
                val result = bridge.callAttr("selftest").toString()
                OverlayBus.post(result)
                Log.i(TAG, "selftest: $result")
            } catch (t: Throwable) {
                OverlayBus.post("selffail|0|0|" + t.javaClass.simpleName)
                Log.e(TAG, "selftest failed", t)
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (projection == null && projectionResultData != null) {
            try {
                val mpm = getSystemService(MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                projection = mpm.getMediaProjection(projectionResultCode, projectionResultData!!)
                if (projection == null) {
                    OverlayBus.post("projection=null — redo step2 consent")
                    return START_STICKY
                }
                startCapture()
            } catch (t: Throwable) {
                OverlayBus.post("proj err: " + t.javaClass.simpleName)
                Log.e(TAG, "getMediaProjection failed", t)
            }
        } else if (projectionResultData == null) {
            OverlayBus.post("no consent — redo step2")
        }
        return START_STICKY
    }

    private fun startCapture() {
        val wm = getSystemService(WINDOW_SERVICE) as WindowManager
        val metrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        wm.defaultDisplay.getRealMetrics(metrics)
        val width = metrics.widthPixels
        val height = metrics.heightPixels
        val dpi = metrics.densityDpi

        try {
            reader = ImageReader.newInstance(width, height, PixelFormat.RGBA_8888, 2)
            virtualDisplay = projection?.createVirtualDisplay(
                "advisor",
                width, height, dpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                reader!!.surface, null, null
            )
            if (virtualDisplay == null) {
                OverlayBus.post("vdisplay=null — no frames will flow")
                return
            }
            Log.i(TAG, "capture started ${width}x${height}")
            OverlayBus.post("cap ${width}x${height} …")
            scheduleTick(width, height)
        } catch (t: Throwable) {
            OverlayBus.post("vdisplay err: " + t.javaClass.simpleName)
            Log.e(TAG, "startCapture failed", t)
        }
    }

    private fun scheduleTick(width: Int, height: Int) {
        worker?.postDelayed({
            if (!busy) {
                busy = true
                grabAndAnalyze(width, height)
            }
            scheduleTick(width, height)
        }, TICK_MS)
    }

    private fun grabAndAnalyze(width: Int, height: Int) {
        var image: android.media.Image? = null
        try {
            image = reader?.acquireLatestImage()
            if (image == null) {
                frames++
                if (frames == 8 || frames % 60 == 0) {
                    OverlayBus.post("no frame x$frames — screen off or projection stale?")
                }
                busy = false
                return
            }
            frames++
            val plane = image.planes[0]
            val buffer: ByteBuffer = plane.buffer
            val rowStride = plane.rowStride
            val tight = ByteArray(width * height * 4)
            val row = ByteArray(rowStride)
            buffer.rewind()
            for (y in 0 until height) {
                buffer.get(row, 0, rowStride)
                System.arraycopy(row, 0, tight, y * width * 4, width * 4)
            }
            image.close(); image = null

            if (frames == 1) {
                OverlayBus.post("frame ok rowStride=$rowStride — analyzing…")
            }
            val py = Python.getInstance()
            val bridge = py.getModule("advisor_bridge")
            val adviceText = bridge.callAttr("analyze_frame", tight, width, height).toString()
            if (adviceText != "skip") {
                OverlayBus.post(adviceText)
            }
        } catch (t: Throwable) {
            Log.e(TAG, "analyze error", t)
            errCount++
            lastErr = t.javaClass.simpleName + ":" + (t.message ?: "")
            if (errCount <= 3 || errCount % 20 == 0) {
                OverlayBus.post("analyze err: $lastErr x$errCount")
            }
        } finally {
            try { image?.close() } catch (_: Throwable) {}
            busy = false
        }
    }

    private fun buildNotification(): Notification {
        val chanId = "capture"
        if (Build.VERSION.SDK_INT >= 26) {
            val chan = NotificationChannel(chanId, "Screen capture", NotificationManager.IMPORTANCE_LOW)
            getSystemService(NotificationManager::class.java).createNotificationChannel(chan)
        }
        return if (Build.VERSION.SDK_INT >= 26) {
            Notification.Builder(this, chanId)
                .setContentTitle("Poker advisor capturing")
                .setSmallIcon(android.R.drawable.ic_menu_camera)
                .build()
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
                .setContentTitle("Poker advisor capturing")
                .setSmallIcon(android.R.drawable.ic_menu_camera)
                .build()
        }
    }

    override fun onDestroy() {
        virtualDisplay?.release()
        reader?.close()
        projection?.stop()
        workerThread?.quitSafely()
        super.onDestroy()
    }

    companion object {
        private const val TAG = "CaptureService"
        private const val NOTIF_ID = 1001
        private const val TICK_MS = 500L

        var projectionResultCode: Int = 0
        var projectionResultData: Intent? = null
    }
}
