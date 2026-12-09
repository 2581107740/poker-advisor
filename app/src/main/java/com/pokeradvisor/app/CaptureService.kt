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
 * Analysis runs on a worker thread; advice strings are pushed to
 * [OverlayService] via [OverlayBus]. At most one frame in flight —
 * everything else is dropped. Live advisor, not a recorder.
 *
 * CALIBRATION REQUIRED: python/layout.json coordinates must match the
 * device resolution + client layout before real use (see README).
 */
class CaptureService : Service() {

    private var projection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var worker: Handler? = null
    private var workerThread: HandlerThread? = null
    @Volatile private var busy = false
    @Volatile private var errCount = 0

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        startForeground(NOTIF_ID, buildNotification())
        workerThread = HandlerThread("advisor-worker").also { it.start() }
        worker = Handler(workerThread!!.looper)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (projection == null && projectionResultData != null) {
            try {
                val mpm = getSystemService(MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                projection = mpm.getMediaProjection(projectionResultCode, projectionResultData!!)
                startCapture()
                OverlayBus.post("capture live ${'${'}0}")
            } catch (t: Throwable) {
                OverlayBus.post("capture err: " + t.javaClass.simpleName + " — reopen app")
                Log.e(TAG, "projection/capture failed", t)
            }
        } else if (projectionResultData == null) {
            OverlayBus.post("no capture consent — redo step2")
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
            Log.i(TAG, "capture started ${width}x${height}")
            OverlayBus.post("capturing ${width}x${height} …")
            scheduleTick(width, height)
        } catch (t: Throwable) {
            OverlayBus.post("virtualdisplay err: " + t.javaClass.simpleName)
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
        try {
            val image = reader?.acquireLatestImage()
            if (image == null) {
                busy = false
                return
            }
            val plane = image.planes[0]
            val buffer: ByteBuffer = plane.buffer
            val pixelStride = plane.pixelStride
            val rowStride = plane.rowStride
            // tight-pack rows (drop row padding) into RGBA bytes
            val tight = ByteArray(width * height * 4)
            val row = ByteArray(rowStride)
            for (y in 0 until height) {
                buffer.get(row, 0, rowStride)
                System.arraycopy(row, 0, tight, y * width * 4, width * 4)
            }
            image.close()

            val py = Python.getInstance()
            val bridge = py.getModule("advisor_bridge")
            val adviceText = bridge.callAttr("analyze_frame", tight, width, height).toString()
            OverlayBus.post(adviceText)
        } catch (t: Throwable) {
            Log.e(TAG, "analyze error", t)
            errCount++
            if (errCount <= 3 || errCount % 20 == 0) {
                OverlayBus.post("analyze err: " + t.javaClass.simpleName + " x" + errCount)
            }
        } finally {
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

        // stashed by MainActivity after the user consents (process lifetime)
        var projectionResultCode: Int = 0
        var projectionResultData: Intent? = null
    }
}
