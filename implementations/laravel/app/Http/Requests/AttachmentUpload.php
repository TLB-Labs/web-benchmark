<?php

namespace App\Http\Requests;

use App\Models\Attachment;
use App\Support\MultipartReader;
use App\Support\Problem;
use App\Support\WorkParent;
use Illuminate\Http\Request;

final class AttachmentUpload
{
    private const MAX_FILE_SIZE = 10_000_000;
    private const SIGNATURES = [
        'application/pdf' => '%PDF-',
        'image/jpeg' => "\xff\xd8\xff",
        'image/png' => "\x89PNG\r\n\x1a\n",
    ];
    private const PARTS = ['parentType', 'parentId', 'file'];

    private function __construct(
        public readonly WorkParent $parentType,
        public readonly string $parentId,
        public readonly string $fileName,
        public readonly string $mediaType,
        public readonly int $size,
        public readonly mixed $stream,
    ) {
    }

    public static function read(Request $request): self
    {
        $header = $request->header('Content-Type', '');
        [$type, $parameters] = self::splitHeader($header);
        if ($type !== 'multipart/form-data') {
            throw new Problem('unsupported_media_type');
        }
        $boundary = MultipartReader::parameters($parameters)['boundary'] ?? '';
        if (! preg_match("~\A[0-9A-Za-z'()+_,./:=? -]{0,69}[0-9A-Za-z'()+_,./:=?-]\z~D", $boundary)) {
            throw new Problem('malformed_request');
        }
        $reader = new MultipartReader($request->getContent(true), $boundary);

        $fields = [];
        $errors = [];
        $seen = [];
        $file = null;
        $fileName = null;
        $fileType = '';
        $size = 0;
        for ($more = $reader->start(); $more;) {
            $headers = $reader->headers();
            [$disposition, $parameters] = self::splitHeader($headers['content-disposition'] ?? '');
            $attributes = MultipartReader::parameters($parameters);
            $name = $attributes['name'] ?? '';
            if ($disposition !== 'form-data' || $name === '' || ! mb_check_encoding($name, 'UTF-8')) {
                throw new Problem('malformed_request');
            }

            $partType = $headers['content-type'] ?? '';
            $filename = $attributes['filename'] ?? null;
            if (isset($seen[$name])) {
                $errors[] = Problem::field('multipart', $name, 'duplicate');
                $more = $reader->part(static fn () => null);
                continue;
            }
            $seen[$name] = true;
            if (! in_array($name, self::PARTS, true)) {
                $errors[] = Problem::field('multipart', $name, 'unknown_field');
                $more = $reader->part(static fn () => null);
                continue;
            }

            if ($name === 'file') {
                $fileName = $filename;
                $fileType = $partType;
                $file = tmpfile();
                if ($file === false) {
                    throw new Problem('internal_error');
                }
                $more = $reader->part(static function (string $chunk) use ($file, &$size): void {
                    $size += strlen($chunk);
                    if ($size <= self::MAX_FILE_SIZE && fwrite($file, $chunk) !== strlen($chunk)) {
                        throw new Problem('internal_error');
                    }
                });
                continue;
            }

            $value = '';
            $length = 0;
            $more = $reader->part(static function (string $chunk) use (&$value, &$length): void {
                $length += strlen($chunk);
                if ($length <= 256) {
                    $value .= $chunk;
                }
            });
            if ($length <= 256 && ! mb_check_encoding($value, 'UTF-8')) {
                throw new Problem('malformed_request');
            }
            if ($partType !== '' && self::mediaType($partType, ['text/plain']) === null) {
                throw new Problem('unsupported_media_type');
            }
            $fields[$name] = $value;
            $code = match (true) {
                $filename !== null => 'invalid_type',
                $name === 'parentType' && $length > 256 => 'invalid_value',
                $length > 256 => 'invalid_format',
                $name === 'parentType' => Fields::enum($value, Attachment::PARENTS),
                default => Fields::id($value),
            };
            if ($code !== null) {
                $errors[] = Problem::field('multipart', $name, $code);
            }
        }

        if ($size > self::MAX_FILE_SIZE) {
            throw new Problem('attachment_too_large');
        }
        foreach (array_diff(self::PARTS, array_keys($seen)) as $missing) {
            $errors[] = Problem::field('multipart', $missing, 'required');
        }
        if ($file !== null) {
            $code = match (true) {
                $fileName === null => 'required',
                ! mb_check_encoding($fileName, 'UTF-8') => 'invalid_format',
                strlen($fileName) < 1 || strlen($fileName) > 255 || $size === 0 => 'out_of_range',
                in_array($fileName, ['.', '..'], true),
                strpbrk($fileName, '/\\') !== false,
                preg_match('/[\x{0000}-\x{001F}\x{007F}-\x{009F}]/u', $fileName) === 1 => 'invalid_format',
                default => null,
            };
            if ($code !== null) {
                $errors[] = Problem::field('multipart', 'file', $code);
            }
        }
        if ($errors) {
            throw new Problem('validation_failed', $errors);
        }

        $mediaType = self::mediaType($fileType, [...array_keys(self::SIGNATURES), 'text/plain', 'text/csv']);
        rewind($file);
        $prefix = fread($file, 8);
        if ($prefix === false) {
            throw new Problem('internal_error');
        }
        rewind($file);
        $signatureType = null;
        foreach (self::SIGNATURES as $binaryType => $signature) {
            if (str_starts_with($prefix, $signature)) {
                $signatureType = $binaryType;
                break;
            }
        }
        if ($mediaType === null || (isset(self::SIGNATURES[$mediaType]) ? $signatureType !== $mediaType : $signatureType !== null)) {
            throw new Problem('unsupported_media_type');
        }

        return new self(WorkParent::from($fields['parentType']), $fields['parentId'], $fileName, $mediaType, $size, $file);
    }

    private static function splitHeader(string $header): array
    {
        [$type, $rest] = array_pad(explode(';', $header, 2), 2, null);

        return [strtolower(trim($type, " \t")), $rest === null ? '' : ';'.$rest];
    }

    private static function mediaType(string $header, array $allowed): ?string
    {
        [$type, $parameters] = self::splitHeader($header);
        if (! in_array($type, $allowed, true)) {
            return null;
        }
        if ($parameters !== '') {
            $parameters = MultipartReader::parameters($parameters);
            if (! str_starts_with($type, 'text/') || array_keys($parameters) !== ['charset']
                || strcasecmp($parameters['charset'], 'UTF-8') !== 0) {
                return null;
            }
        }

        return $type;
    }
}
