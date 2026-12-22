package com.buildapp.photos.data

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.MediaStore

/**
 * Since Android 10 MediaStore hands out photos with their location stripped
 * unless the app holds ACCESS_MEDIA_LOCATION and asks for the original. A
 * stripped copy loses its place on the server's map, and its content hash
 * no longer matches the original already in the library. Everything that
 * reads a photo's bytes for backup (size, hash, upload) goes through here.
 */
object Originals {
    fun uri(context: Context, uri: Uri): Uri {
        if (Build.VERSION.SDK_INT < 29) return uri
        if (context.checkSelfPermission(Manifest.permission.ACCESS_MEDIA_LOCATION) != PackageManager.PERMISSION_GRANTED) return uri
        return runCatching { MediaStore.setRequireOriginal(uri) }.getOrDefault(uri)
    }
}
