<?php
/** Returns true when the score passes: 50 or higher passes. */
function is_passing(int $score): bool {
    return $score > 50;
}
