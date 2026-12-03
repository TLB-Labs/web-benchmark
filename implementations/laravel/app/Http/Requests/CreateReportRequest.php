<?php

namespace App\Http\Requests;

use App\Models\Membership;
use App\Models\Report;
use App\Support\Problem;
use DateTimeImmutable;
use DateTimeZone;
use Illuminate\Contracts\Validation\Validator;
use Illuminate\Support\Facades\Gate;

final class CreateReportRequest extends BodyRequest
{
    public function authorize(): bool
    {
        Gate::authorize('viewAny', [Report::class, $this->attributes->get(Membership::class)]);

        return true;
    }

    public function idempotencyKey(): string
    {
        $header = 'Idempotency-Key';
        $value = $this->headers->get($header);
        $error = match (true) {
            $value === null => 'required',
            count($this->headers->all($header)) > 1 || str_contains($value, ',') => 'duplicate',
            ! preg_match('/\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\z/', $value)
                => 'invalid_format',
            default => null,
        };
        if ($error !== null) {
            throw new Problem('invalid_parameters', [Problem::field('header', $header, $error)]);
        }

        return $value;
    }

    public function rules(): array
    {
        $this->idempotencyKey();

        return parent::rules();
    }

    protected function fields(): array
    {
        return [
            'fromDate' => [true, null, Fields::date(...)],
            'toDate' => [true, null, Fields::date(...)],
            'projectId' => [false, null, fn ($value) => $value === null ? null : Fields::id($value)],
        ];
    }

    public function withValidator(Validator $validator): void
    {
        parent::withValidator($validator);
        $validator->after(function (Validator $validator): void {
            if ($validator->errors()->hasAny(['fromDate', 'toDate'])) {
                return;
            }
            $dates = $validator->getData();
            $from = new DateTimeImmutable($dates['fromDate'], new DateTimeZone('UTC'));
            $to = new DateTimeImmutable($dates['toDate'], new DateTimeZone('UTC'));
            if ($to < $from) {
                $validator->errors()->add('toDate', 'invalid_combination');
            } elseif ($from->diff($to)->days > 365) {
                $validator->errors()->add('toDate', 'out_of_range');
            }
        });
    }
}
