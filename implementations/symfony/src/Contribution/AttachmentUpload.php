<?php

declare(strict_types=1);

namespace App\Contribution;

use App\Http\Parameters;
use App\Http\Problem;
use Symfony\Component\HttpFoundation\File\UploadedFile;
use Symfony\Component\HttpFoundation\HeaderUtils;
use Symfony\Component\HttpFoundation\Request;

final class AttachmentUpload
{
    private const SIGNATURES = [
        'application/pdf' => '%PDF-',
        'image/jpeg' => "\xff\xd8\xff",
        'image/png' => "\x89PNG\r\n\x1a\n",
    ];

    public static function read(Request $request): array
    {
        $header = $request->headers->get('Content-Type', '');
        if (strtolower(trim(explode(';', $header, 2)[0])) !== 'multipart/form-data') {
            throw new Problem('unsupported_media_type');
        }
        $boundary = HeaderUtils::combine(array_slice(HeaderUtils::split($header, ';='), 1))['boundary'] ?? '';
        if (!is_string($boundary) || !preg_match("~\A[0-9A-Za-z'()+_,./:=? -]{0,69}[0-9A-Za-z'()+_,./:=?-]\z~D", $boundary)) {
            throw new Problem('malformed_request');
        }

        $fields = $request->request->all();
        $file = $request->files->all()['file'] ?? null;
        $errors = [];
        foreach (['parentType', 'parentId'] as $key) {
            $value = $fields[$key] ?? null;
            if (is_string($value) && !mb_check_encoding($value, 'UTF-8')) {
                throw new Problem('malformed_request');
            }
            $code = match (true) {
                $value === null => 'required',
                !is_string($value) => 'invalid_type',
                $key === 'parentType' => in_array($value, Parents::ATTACHMENTS, true) ? null : 'invalid_value',
                default => Parameters::idError($value),
            };
            if ($code !== null) {
                $errors[] = Problem::field('multipart', $key, $code);
            }
        }
        $code = self::fileError($file);
        if ($code !== null) {
            $errors[] = Problem::field('multipart', 'file', $code);
        }
        if ($errors !== []) {
            throw new Problem('validation_failed', $errors);
        }

        return [$fields['parentType'], (int) $fields['parentId'], $file, self::mediaType($file)];
    }

    private static function fileError(mixed $file): ?string
    {
        if (!$file instanceof UploadedFile) {
            return $file === null ? 'required' : 'invalid_type';
        }
        if ($file->getError() === UPLOAD_ERR_FORM_SIZE) {
            return 'out_of_range';
        }
        match ($file->getError()) {
            UPLOAD_ERR_OK => null,
            UPLOAD_ERR_PARTIAL => throw new Problem('malformed_request'),
            UPLOAD_ERR_INI_SIZE => throw new Problem('attachment_too_large'),
            default => throw new Problem('service_unavailable'),
        };
        $name = $file->getClientOriginalName();
        $size = $file->getSize();
        if ($size > 10_000_000) {
            throw new Problem('attachment_too_large');
        }

        return match (true) {
            $size === 0, strlen($name) < 1, strlen($name) > 255 => 'out_of_range',
            !mb_check_encoding($name, 'UTF-8'), in_array($name, ['.', '..'], true),
            str_contains($name, '/'), str_contains($name, '\\'),
            preg_match('/[\x{0000}-\x{001F}\x{007F}-\x{009F}]/u', $name) === 1 => 'invalid_format',
            default => null,
        };
    }

    private static function mediaType(UploadedFile $file): string
    {
        $type = strtolower(trim($file->getClientMimeType()));
        $prefix = file_get_contents($file->getPathname(), length: 8);
        if ($prefix === false) {
            throw new Problem('service_unavailable');
        }
        foreach (self::SIGNATURES as $binaryType => $signature) {
            if (str_starts_with($prefix, $signature)) {
                if ($type === $binaryType) {
                    return $type;
                }
                throw new Problem('unsupported_media_type');
            }
        }

        return match ($type) {
            'text/plain', 'text/csv' => $type,
            default => throw new Problem('unsupported_media_type'),
        };
    }
}
