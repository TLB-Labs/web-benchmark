<?php

declare(strict_types=1);

namespace App\Storage;

use Aws\CommandInterface;
use Closure;
use League\Flysystem\FilesystemOperator;
use Symfony\Component\HttpFoundation\File\UploadedFile;

final readonly class Objects
{
    public function __construct(private FilesystemOperator $storage)
    {
    }

    public function upload(string $key, UploadedFile $file, string $mediaType): void
    {
        $stream = fopen($file->getPathname(), 'rb');
        if ($stream === false) {
            throw new \RuntimeException('Could not open temporary attachment.');
        }
        try {
            $this->write($key, $stream, $mediaType, static fn (): float => 30.0);
        } finally {
            fclose($stream);
        }
    }

    /** @param resource $stream */
    public function write(string $key, $stream, string $mediaType, Closure $remaining): void
    {
        $limit = static function (CommandInterface $command) use ($remaining): void {
            $timeout = $remaining();
            $command['@http'] = ['timeout' => $timeout, 'connect_timeout' => min(3.0, $timeout)];
        };
        $this->storage->writeStream($key, $stream, [
            'ContentType' => $mediaType,
            'before_initiate' => $limit,
            'before_upload' => $limit,
            'before_complete' => $limit,
        ]);
    }

    /** @return resource */
    public function read(string $key)
    {
        return $this->storage->readStream($key);
    }

    public function delete(string $key): void
    {
        $this->storage->delete($key);
    }
}
