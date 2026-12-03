<?php
declare(strict_types=1);

require __DIR__ . '/vendor/autoload.php';

use Aws\S3\S3Client;
use League\Flysystem\AwsS3V3\AwsS3V3Adapter;
use League\Flysystem\Filesystem;

function verifyStream($body): void
{
    $hash = hash_init('sha256');
    $count = 0;
    try {
        while (!feof($body)) {
            $bytes = fread($body, 128 * 1024);
            if ($bytes === false) {
                throw new RuntimeException('stream read failed');
            }
            hash_update($hash, $bytes);
            $count += strlen($bytes);
        }
    } finally {
        fclose($body);
    }
    $actual = hash_final($hash);
    $expected = trim(file_get_contents('/fixture/sha256'));
    if ($count !== 10_000_000 || $actual !== $expected) {
        throw new RuntimeException("download mismatch bytes=$count sha256=$actual");
    }
    echo "PASS download bytes=$count sha256=$actual\n";
}

function reportMemory(string $operation, int $startingMemory): void
{
    $peak = memory_get_peak_usage() - $startingMemory;
    echo "MEASURE $operation PHP allocator peak above baseline=$peak\n";
    if ($peak >= 10_000_000) {
        throw new RuntimeException("$operation allocated at least the object size");
    }
}

function attempt(callable $operation): bool
{
    try {
        $operation();
        return true;
    } catch (Throwable $error) {
        echo 'FAIL ', $error::class, ': ', $error->getMessage(), "\n";
        return false;
    }
}

$failed = false;
foreach (['default', 'when_supported', 'when_required', 'crc64'] as $mode) {
    $prefix = getenv('S3_RUN');
    $key = "$prefix/flysystem/$mode/attachment.bin";
    echo "\n=== Flysystem mode=$mode key=$key ===\n";
    $options = [
        'version' => 'latest',
        'region' => getenv('AWS_REGION'),
        'endpoint' => getenv('S3_ENDPOINT'),
        'use_path_style_endpoint' => true,
        'credentials' => [
            'key' => getenv('AWS_ACCESS_KEY_ID'),
            'secret' => getenv('AWS_SECRET_ACCESS_KEY'),
        ],
        'retries' => 0,
        'http' => ['connect_timeout' => 5, 'timeout' => 30],
    ];
    if ($mode === 'when_supported' || $mode === 'when_required') {
        $options['request_checksum_calculation'] = $mode;
        $options['response_checksum_validation'] = $mode;
    }

    $s3 = new S3Client($options);
    $filesystem = new Filesystem(new AwsS3V3Adapter($s3, getenv('S3_BUCKET')));
    $uploaded = attempt(function () use ($filesystem, $key, $mode): void {
        memory_reset_peak_usage();
        $startingMemory = memory_get_usage();
        $source = fopen(getenv('S3_FILE'), 'rb');
        try {
            $options = $mode === 'crc64' ? ['ChecksumAlgorithm' => 'CRC64NVME'] : [];
            $filesystem->writeStream($key, $source, $options);
        } finally {
            if (is_resource($source)) {
                fclose($source);
            }
        }
        reportMemory("upload", $startingMemory);
        echo "PASS upload using Flysystem writeStream\n";
    });
    $downloaded = $uploaded && attempt(function () use ($filesystem, $key): void {
        memory_reset_peak_usage();
        $startingMemory = memory_get_usage();
        verifyStream($filesystem->readStream($key));
        reportMemory("download", $startingMemory);
    });
    $deleted = attempt(function () use ($filesystem, $key): void {
        $filesystem->delete($key);
        if ($filesystem->fileExists($key)) {
            throw new RuntimeException('object still exists after delete');
        }
        echo "PASS delete and HEAD 404\n";
    });
    $missing = attempt(function () use ($filesystem, $key): void {
        $filesystem->delete("{$key}-never-created");
        echo "PASS delete missing key\n";
    });
    $failed = $failed || !$uploaded || !$downloaded || !$deleted || !$missing;
}
exit($failed ? 1 : 0);
