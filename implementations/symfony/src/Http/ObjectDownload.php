<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\StreamedResponse;
use Throwable;

final class ObjectDownload extends StreamedResponse
{
    /** @param resource $stream */
    public function __construct($stream, private readonly string $mediaType, string $disposition, ?int $size = null)
    {
        try {
            $first = fread($stream, 1);
            if ($first === false || $first === '') {
                throw new Problem('service_unavailable');
            }
        } catch (Throwable) {
            fclose($stream);
            throw new Problem('service_unavailable');
        }

        parent::__construct(static function () use ($stream, $first, $size): void {
            try {
                echo $first;
                $remaining = $size === null ? PHP_INT_MAX : $size - 1;
                while ($remaining > 0 && !feof($stream)) {
                    $chunk = fread($stream, min($remaining, 64 * 1024));
                    if ($chunk === false || $chunk === '') {
                        break;
                    }
                    echo $chunk;
                    $remaining -= strlen($chunk);
                }
                if ($size !== null && $remaining > 0) {
                    error_log('Attachment download ended before all bytes were sent.');
                }
            } catch (Throwable) {
                error_log('Object download stream failed.');
            } finally {
                fclose($stream);
            }
        }, headers: ['Content-Type' => $mediaType, 'Content-Disposition' => $disposition]
            + ($size === null ? [] : ['Content-Length' => (string) $size]));
    }

    public function prepare(Request $request): static
    {
        parent::prepare($request);
        $this->headers->set('Content-Type', $this->mediaType);

        return $this;
    }

    public function sendHeaders(?int $statusCode = null): static
    {
        $charset = ini_get('default_charset');
        ini_set('default_charset', '');
        try {
            return parent::sendHeaders($statusCode);
        } finally {
            ini_set('default_charset', $charset);
        }
    }

    public static function attachmentDisposition(string $name): string
    {
        $fallback = preg_replace('/[^A-Za-z0-9 ._-]/u', '_', $name);
        if (in_array(trim($fallback, ' '), ['', '.', '..'], true)) {
            $fallback = 'attachment';
        }
        $encoded = strtr(rawurlencode($name), [
            '%21' => '!', '%23' => '#', '%24' => '$', '%26' => '&', '%2B' => '+',
            '%5E' => '^', '%60' => chr(96), '%7C' => '|',
        ]);

        return "attachment; filename=\"{$fallback}\"; filename*=UTF-8''{$encoded}";
    }
}
