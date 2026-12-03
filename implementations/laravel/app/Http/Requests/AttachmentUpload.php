<?php

namespace App\Http\Requests;

use App\Models\Attachment;
use App\Models\Membership;
use App\Support\Problem;
use App\Support\QueryParameters;
use Illuminate\Contracts\Validation\Validator;
use Illuminate\Foundation\Http\FormRequest;
use Illuminate\Http\UploadedFile;
use Illuminate\Support\Facades\Gate;
use Symfony\Component\HttpFoundation\HeaderUtils;

final class AttachmentUpload extends FormRequest
{
    private const MAX_FILE_SIZE = 10_000_000;
    private const SIGNATURES = [
        'application/pdf' => '%PDF-',
        'image/jpeg' => "\xff\xd8\xff",
        'image/png' => "\x89PNG\r\n\x1a\n",
    ];

    public string $mediaType;

    public function authorize(): bool
    {
        Gate::authorize('create', [Attachment::class, $this->attributes->get(Membership::class)]);

        return true;
    }

    public function validationData(): array
    {
        $fields = $this->request->all();
        unset($fields['file']);

        return array_replace($fields, $this->allFiles());
    }

    public function rules(): array
    {
        QueryParameters::read($this);
        $header = $this->header('Content-Type', '');
        [$type] = explode(';', $header, 2);
        if (strtolower(trim($type)) !== 'multipart/form-data') {
            throw new Problem('unsupported_media_type');
        }
        $parameters = array_slice(HeaderUtils::split($header, ';='), 1);
        $boundary = HeaderUtils::combine($parameters)['boundary'] ?? '';
        if (! is_string($boundary) || ! preg_match("~\A[0-9A-Za-z'()+_,./:=? -]{0,69}[0-9A-Za-z'()+_,./:=?-]\z~D", $boundary)) {
            throw new Problem('malformed_request');
        }

        $fields = $this->request->all();
        foreach (['parentType', 'parentId'] as $name) {
            $value = $fields[$name] ?? null;
            if (is_string($value) && ! mb_check_encoding($value, 'UTF-8')) {
                throw new Problem('malformed_request');
            }
        }

        $file = $this->file('file');
        if ($file instanceof UploadedFile) {
            match ($file->getError()) {
                UPLOAD_ERR_INI_SIZE => throw new Problem('attachment_too_large'),
                UPLOAD_ERR_PARTIAL => throw new Problem('malformed_request'),
                UPLOAD_ERR_FORM_SIZE => throw new Problem('validation_failed', [
                    Problem::field('multipart', 'file', 'out_of_range'),
                ]),
                UPLOAD_ERR_OK => null,
                default => throw new Problem('internal_error'),
            };
        }

        return [
            'parentType' => ['bail', 'present', new WireValue(fn ($value) => Fields::enum($value, Attachment::PARENTS))],
            'parentId' => ['bail', 'present', new WireValue(Fields::id(...))],
            'file' => ['bail', 'required', 'file', new WireValue(self::checkFile(...))],
        ];
    }

    public function messages(): array
    {
        return ['present' => 'required', 'required' => 'required', 'file.file' => 'invalid_type'];
    }

    protected function failedValidation(Validator $validator): never
    {
        $errors = [];
        foreach ($validator->errors()->messages() as $field => $codes) {
            foreach ($codes as $code) {
                $errors[] = Problem::field('multipart', $field, $code);
            }
        }

        throw new Problem('validation_failed', $errors);
    }

    private static function checkFile(UploadedFile $file): ?string
    {
        $name = $file->getClientOriginalName();
        $size = $file->getSize();
        if ($size > self::MAX_FILE_SIZE) {
            throw new Problem('attachment_too_large');
        }

        return match (true) {
            ! mb_check_encoding($name, 'UTF-8') => 'invalid_format',
            $name === '', strlen($name) > 255, $size === 0 => 'out_of_range',
            in_array($name, ['.', '..'], true), strpbrk($name, '/\\') !== false,
            preg_match('/[\x{0000}-\x{001F}\x{007F}-\x{009F}]/u', $name) === 1 => 'invalid_format',
            default => null,
        };
    }

    protected function passedValidation(): void
    {
        $file = $this->validated('file');
        $type = strtolower(trim($file->getClientMimeType(), " \t"));
        if (! isset(self::SIGNATURES[$type]) && ! in_array($type, ['text/plain', 'text/csv'], true)) {
            throw new Problem('unsupported_media_type');
        }

        $prefix = file_get_contents($file->getPathname(), length: 8);
        if ($prefix === false) {
            throw new Problem('internal_error');
        }
        foreach (self::SIGNATURES as $binaryType => $signature) {
            if (str_starts_with($prefix, $signature) !== ($type === $binaryType)) {
                throw new Problem('unsupported_media_type');
            }
        }

        $this->mediaType = $type;
    }
}
