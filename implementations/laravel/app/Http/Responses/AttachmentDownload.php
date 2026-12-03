<?php

namespace App\Http\Responses;

use App\Models\Attachment;
use App\Support\Problem;
use Illuminate\Support\Facades\Log;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\StreamedResponse;
use Throwable;

final class AttachmentDownload extends StreamedResponse
{
    public function __construct(private readonly Attachment $attachment, $stream)
    {
        // Verify the first byte before handing the response to the server.
        try {
            $first = fread($stream, 1);
            if ($first === false || $first === '') {
                throw new Problem('service_unavailable');
            }
        } catch (Throwable) {
            fclose($stream);

            throw new Problem('service_unavailable');
        }

        parent::__construct(static function () use ($stream, $first, $attachment): void {
            try {
                echo $first;
                $remaining = $attachment->size_bytes - 1;
                while ($remaining > 0) {
                    $chunk = fread($stream, min($remaining, 64 * 1024));
                    if ($chunk === false || $chunk === '') {
                        break;
                    }
                    echo $chunk;
                    $remaining -= strlen($chunk);
                }
                if ($remaining > 0) {
                    Log::warning('Attachment download ended before all bytes were sent.');
                }
            } catch (Throwable $error) {
                report($error);
            } finally {
                fclose($stream);
            }
        }, 200, [
            'Content-Type' => $attachment->media_type,
            'Content-Length' => (string) $attachment->size_bytes,
            'Content-Disposition' => self::disposition($attachment->file_name),
        ]);
    }

    public function prepare(Request $request): static
    {
        parent::prepare($request);
        // The stored type describes opaque bytes, including text with no charset declaration.
        $this->headers->set('Content-Type', $this->attachment->media_type);

        return $this;
    }

    public function sendHeaders(?int $statusCode = null): static
    {
        // PHP's SAPI also appends a default charset to a text Content-Type.
        $charset = ini_get('default_charset');
        ini_set('default_charset', '');
        try {
            return parent::sendHeaders($statusCode);
        } finally {
            ini_set('default_charset', $charset);
        }
    }

    private static function disposition(string $name): string
    {
        $fallback = preg_replace('/[^A-Za-z0-9 ._-]/u', '_', $name);
        if (in_array(trim($fallback, ' '), ['', '.', '..'], true)) {
            $fallback = 'attachment';
        }
        $extended = strtr(rawurlencode($name), [
            '%21' => '!', '%23' => '#', '%24' => '$', '%26' => '&', '%2B' => '+',
            '%5E' => '^', '%60' => chr(96), '%7C' => '|',
        ]);

        return "attachment; filename=\"{$fallback}\"; filename*=UTF-8''{$extended}";
    }
}
