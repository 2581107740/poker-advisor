package com.pokeradvisor.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.graphics.Color
import android.graphics.PixelFormat
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.TypedValue
import android.view.Gravity
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView

/** Tiny in-process bus so CaptureService can push advice text to the overlay. */
object OverlayBus {
    private var listener: ((String) -> Unit)? = null
    @Volatile var latest: String = "waiting for first frame…"

    fun post(text: String) {
        latest = text
        Handler(Looper.getMainLooper()).post { listener?.invoke(text) }
    }

    fun subscribe(l: (String) -> Unit) {
        listener = l
        // replay the latest status immediately so nothing posted before
        // the overlay finished attaching is lost
        Handler(Looper.getMainLooper()).post { listener?.invoke(latest) }
    }
}

/**
 * SYSTEM_ALERT_WINDOW overlay: compact always-on-top advice card.
 *
 * Shows the action in large colored type + equity + one-line reasoning.
 * Draggable by long-press (position persists for the session). Does not
 * intercept touches outside its own bounds — the poker client remains
 * fully playable underneath.
 */
class OverlayService : Service() {

    private lateinit var wm: WindowManager
    private var view: LinearLayout? = null
    private lateinit var actionText: TextView
    private lateinit var detailText: TextView

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        startForeground(NOTIF_ID, buildNotification())
        wm = getSystemService(WINDOW_SERVICE) as WindowManager
        createOverlay()
        OverlayBus.subscribe { text -> render(text) }
    }

    private fun createOverlay() {
        val type = if (Build.VERSION.SDK_INT >= 26)
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else
            @Suppress("DEPRECATION")
            WindowManager.LayoutParams.TYPE_PHONE

        val params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            type,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.END
            x = 24
            y = 200   // CALIBRATE: default resting spot, drag to taste
        }

        actionText = TextView(this).apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 30f)
            setTextColor(Color.GREEN)
            text = "--"
        }
        detailText = TextView(this).apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setTextColor(Color.LTGRAY)
            text = "booting…"
        }
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(0xCC10141C.toInt())  // translucent dark card
            setPadding(28, 16, 28, 16)
            addView(actionText)
            addView(detailText)
        }

        // drag by long-press + move
        var dragX = 0f; var dragY = 0f; var startX = 0; var startY = 0
        card.setOnTouchListener { _, ev ->
            when (ev.action) {
                android.view.MotionEvent.ACTION_DOWN -> {
                    dragX = ev.rawX; dragY = ev.rawY
                    startX = params.x; startY = params.y
                    true
                }
                android.view.MotionEvent.ACTION_MOVE -> {
                    params.x = startX - (ev.rawX - dragX).toInt()
                    params.y = startY + (ev.rawY - dragY).toInt()
                    wm.updateViewLayout(card, params)
                    true
                }
                else -> false
            }
        }

        wm.addView(card, params)
        view = card
    }

    private fun render(advice: String) {
        // wire format from python: "ACTION|size|equity|line1 / line2 / line3"
        val parts = advice.split("|")
        if (parts.size >= 3) {
            actionText.text = parts[0].uppercase()
            actionText.setTextColor(colorFor(parts[0]))
            detailText.text = "size ${parts[1]}  eq ${parts[2]}" +
                (if (parts.size > 3) "\n" + parts[3] else "")
        } else {
            actionText.text = "--"
            detailText.text = advice
        }
    }

    private fun colorFor(action: String): Int = when (action.lowercase()) {
        "fold" -> Color.rgb(244, 67, 54)
        "check" -> Color.rgb(255, 193, 7)
        "call" -> Color.rgb(3, 169, 244)
        "bet", "raise", "3bet" -> Color.rgb(76, 175, 80)
        "allin" -> Color.rgb(156, 39, 176)
        else -> Color.WHITE
    }

    private fun buildNotification(): Notification {
        val chanId = "overlay"
        if (Build.VERSION.SDK_INT >= 26) {
            val chan = NotificationChannel(chanId, "Overlay", NotificationManager.IMPORTANCE_LOW)
            getSystemService(NotificationManager::class.java).createNotificationChannel(chan)
        }
        return if (Build.VERSION.SDK_INT >= 26) {
            Notification.Builder(this, chanId)
                .setContentTitle("Poker advisor overlay")
                .setSmallIcon(android.R.drawable.ic_menu_view)
                .build()
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
                .setContentTitle("Poker advisor overlay")
                .setSmallIcon(android.R.drawable.ic_menu_view)
                .build()
        }
    }

    override fun onDestroy() {
        view?.let { wm.removeView(it) }
        super.onDestroy()
    }

    companion object {
        private const val NOTIF_ID = 1002
    }
}
