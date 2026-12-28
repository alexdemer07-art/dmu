package com.ozgen.navicloud.ui.components

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.ozgen.navicloud.ui.i18n.LocalStrings

/**
 * Первый заход в пустую библиотеку: вместо немой сетки треков — предложение
 * импортировать плейлист и гайд, как сделать его публичным.
 *
 * Показывается по условию «любимых нет», а не по флагу в настройках: у нового
 * человека это и есть первый заход, а как только он что-то импортирует, окно
 * перестаёт появляться само — хранить состояние не нужно.
 */
@Composable
fun WelcomeDialog(onImport: () -> Unit, onDismiss: () -> Unit) {
    val strings = LocalStrings.current
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(strings.welcomeTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                Text(strings.welcomeBody, style = MaterialTheme.typography.bodyMedium)
                Spacer(Modifier.height(12.dp))
                Text(strings.importHowTitle, style = MaterialTheme.typography.titleSmall)
                Spacer(Modifier.height(4.dp))
                Text(strings.importHowBody, style = MaterialTheme.typography.bodySmall)
                Spacer(Modifier.height(12.dp))
                Text(strings.importVpnNote, style = MaterialTheme.typography.bodySmall)
            }
        },
        confirmButton = {
            TextButton(onClick = onImport) { Text(strings.welcomeImport) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text(strings.welcomeSkip) }
        },
    )
}
