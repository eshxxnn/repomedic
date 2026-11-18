<?php
// RepoMedic structured runner for PHP. Runs INSIDE the Docker sandbox only.
//
// Usage: php runner.php spec.json
// Loads the target file (plus Composer's autoloader when present), then for each probe (control, then
// bug) evaluates the experiment's setup and call in a fresh function scope and records what HAPPENED
// (a value or a thrown Throwable). The host compares observations to expectations fixed in advance.
// Output: one nonce-prefixed JSON line.
//
// Tamper checks: PHP can't redefine functions or methods at runtime (without extensions such as runkit,
// which the sandbox doesn't have), so the fingerprint is the set of user-defined functions and the
// methods of every user-defined class, before and after each probe.

$spec = json_decode(file_get_contents($argv[1]), true);
$nonce = $spec['nonce'];
$report = ['probes' => []];
$emit = function () use (&$report, $nonce) {
    fwrite(STDOUT, $nonce . ' ' . json_encode($report, JSON_PARTIAL_OUTPUT_ON_ERROR | JSON_INVALID_UTF8_SUBSTITUTE) . "\n");
};

foreach (['vendor/autoload.php'] as $auto) {
    if (is_file($auto)) {
        require_once $auto;
    }
}
try {
    require_once $spec['target'];
    $report['module'] = $spec['target'];
} catch (Throwable $e) {
    $report['import_error'] = substr(get_class($e) . ': ' . $e->getMessage(), 0, 1500);
    $emit();
    exit(0);
}

function repomedic_fingerprint(): array {
    $fp = [];
    foreach (get_defined_functions()['user'] as $f) {
        $r = new ReflectionFunction($f);
        $fp["fn:$f"] = $r->getFileName() . ':' . $r->getStartLine();
    }
    foreach (get_declared_classes() as $c) {
        $rc = new ReflectionClass($c);
        if ($rc->isInternal()) {
            continue;
        }
        foreach ($rc->getMethods() as $m) {
            $fp["m:$c::" . $m->getName()] = $m->getFileName() . ':' . $m->getStartLine();
        }
    }
    return $fp;
}

function repomedic_observe($value): array {
    $out = ['outcome' => 'value', 'type' => get_debug_type($value), 'repr' => substr(var_export($value, true) ?? '', 0, 2000)];
    $json = json_encode($value);
    if ($json !== false) {
        $out['json'] = json_decode($json, true);
        if ($value === null) {
            $out['json'] = null;
        }
    }
    return $out;
}

function repomedic_probe(array $probe, array &$rec): void {
    $__rm_stage = 'setup';
    try {
        if (trim($probe['setup'] ?? '') !== '') {
            eval($probe['setup'] . ';');
        }
        $__rm_stage = 'call';
        $result = eval('return (' . $probe['call'] . ');');
        if (trim($probe['observe'] ?? '') !== '') {
            $__rm_stage = 'observe';
            $result = eval('return (' . $probe['observe'] . ');');
        }
        $rec += repomedic_observe($result);
    } catch (Throwable $e) {
        $rec['outcome'] = $__rm_stage === 'setup' ? 'setup_error' : 'raised';
        $rec['exc_type'] = get_class($e);
        $rec['exc_msg'] = substr($e->getMessage(), 0, 500);
    }
}

$before = repomedic_fingerprint();
foreach ($spec['probes'] as $probe) {
    $rec = ['name' => $probe['name']];
    repomedic_probe($probe, $rec);
    $after = repomedic_fingerprint();
    $changed = [];
    foreach (array_unique(array_merge(array_keys($before), array_keys($after))) as $k) {
        if (($before[$k] ?? null) !== ($after[$k] ?? null) && isset($before[$k])) {
            $changed[] = $k;  // new helper classes/functions are fine; changed or removed ones are not
        }
    }
    sort($changed);
    if ($changed) {
        $rec['tampered'] = array_slice($changed, 0, 20);
    }
    $report['probes'][] = $rec;
}
$emit();
