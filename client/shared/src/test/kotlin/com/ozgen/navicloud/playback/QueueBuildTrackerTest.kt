package com.ozgen.navicloud.playback

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class QueueBuildTrackerTest {
    @Test
    fun `cancelled previous build keeps flag while the new build is still running`() {
        val builds = QueueBuildTracker()
        assertFalse(builds.isBuilding)

        builds.enter()
        builds.enter()
        builds.exit()
        assertTrue(builds.isBuilding, "старый finally не должен снимать флаг новой сборки")

        builds.exit()
        assertFalse(builds.isBuilding)
        builds.exit()
        assertFalse(builds.isBuilding)
    }
}
