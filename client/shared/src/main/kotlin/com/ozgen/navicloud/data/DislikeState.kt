package com.ozgen.navicloud.data

import kotlinx.serialization.Serializable

/** Отложенная отправка: что нажали и в какую сторону. */
@Serializable
data class DislikeEntry(val id: String, val disliked: Boolean)

/**
 * Локальное зеркало запретов и очередь отправки.
 *
 * `ids` — то, что человек уже видит нажатым; `pending` — то, что сервер ещё
 * не подтвердил. Это разные вещи: UI не должен ждать сеть, а нажатие без сети
 * не должно теряться.
 */
@Serializable
data class DislikeState(
    val ids: List<String> = emptyList(),
    val pending: List<DislikeEntry> = emptyList(),
)

/** Нажатие: состояние меняется сразу, прошлая отправка этого трека заменяется новой. */
fun DislikeState.withChange(id: String, disliked: Boolean): DislikeState = copy(
    ids = if (disliked) (ids + id).distinct() else ids.filterNot { it == id },
    pending = pending.filterNot { it.id == id } + DislikeEntry(id, disliked),
)

/** Подтверждение убирает ровно свою отправку, а не более позднюю с тем же id. */
fun DislikeState.withoutPending(id: String, disliked: Boolean): DislikeState =
    copy(pending = pending.filterNot { it.id == id && it.disliked == disliked })
