package com.ozgen.navicloud.ui.screens.search

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.dp
import com.ozgen.navicloud.ui.res.Res
import com.ozgen.navicloud.ui.res.dance_01
import com.ozgen.navicloud.ui.res.dance_02
import com.ozgen.navicloud.ui.res.dance_03
import com.ozgen.navicloud.ui.res.dance_04
import kotlinx.coroutines.delay
import org.jetbrains.compose.resources.painterResource

/** Четырёхкадровый призрак, пока идёт поиск. Общий для Android и desktop. */
@Composable
fun SearchGhost(modifier: Modifier = Modifier) {
    val p1 = painterResource(Res.drawable.dance_01)
    val p2 = painterResource(Res.drawable.dance_02)
    val p3 = painterResource(Res.drawable.dance_03)
    val p4 = painterResource(Res.drawable.dance_04)
    val frames = remember(p1, p2, p3, p4) { listOf(p1, p2, p3, p4) }
    var frame by remember { mutableIntStateOf(0) }

    LaunchedEffect(frames) {
        while (true) {
            delay(170)
            frame = (frame + 1) % frames.size
        }
    }

    Box(modifier = modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Image(
            painter = frames[frame],
            contentDescription = null,
            modifier = Modifier.size(132.dp),
            contentScale = ContentScale.Fit,
        )
    }
}
