package com.ozgen.navicloud.update

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class UpdateVersionTest {

    @Test
    fun newerCodeMeansUpdate() {
        assertTrue(UpdateVersion.isNewer(current = 20, remote = 21))
        assertTrue(UpdateVersion.isNewer(current = 0, remote = 1))
    }

    @Test
    fun sameCodeIsNotAnUpdate() {
        assertFalse(UpdateVersion.isNewer(current = 21, remote = 21))
    }

    @Test
    fun olderCodeDoesNotDowngrade() {
        assertFalse(UpdateVersion.isNewer(current = 21, remote = 20))
    }

    @Test
    fun zeroAndGarbageAreNeverAnUpdate() {
        assertFalse(UpdateVersion.isNewer(current = 20, remote = 0))
        assertFalse(UpdateVersion.isNewer(current = 20, remote = -1))
        assertFalse(UpdateVersion.isNewer(current = -1, remote = -1))
    }
}
