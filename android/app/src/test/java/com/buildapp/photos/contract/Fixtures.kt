package com.buildapp.photos.contract

import java.io.File

/** Server responses recorded by server/tests/integration/test_contracts.py. */
object Fixtures {
    val dir: File = File(System.getProperty("contracts.dir") ?: "../../contracts")

    fun text(name: String): String {
        val f = File(dir, "$name.json")
        check(f.exists()) { "missing contract fixture $f (run the server contract tests)" }
        return f.readText()
    }
}
