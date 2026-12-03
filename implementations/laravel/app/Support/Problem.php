<?php

namespace App\Support;

use Aws\Exception\AwsException;
use Illuminate\Http\JsonResponse;
use League\Flysystem\FilesystemException;
use RuntimeException;

final class Problem extends RuntimeException
{
    private const TYPES = [
        'malformed_request' => [400, 'Malformed request', 'The request syntax or encoding is invalid.'],
        'invalid_parameters' => [400, 'Invalid parameters', 'One or more request parameters are invalid.'],
        'invalid_credentials' => [400, 'Invalid credentials', 'The email or password is incorrect.'],
        'unauthenticated' => [401, 'Unauthenticated', 'A valid bearer token is required.'],
        'forbidden' => [403, 'Forbidden', 'The action is not permitted.'],
        'not_found' => [404, 'Not found', 'The requested resource was not found.'],
        'stale_version' => [409, 'Stale version', 'Read the current version before retrying.'],
        'lifecycle_conflict' => [409, 'Lifecycle conflict', 'The action is incompatible with the current lifecycle.'],
        'budget_exceeded' => [409, 'Budget exceeded', 'The project budget would be exceeded.'],
        'schedule_overlap' => [409, 'Schedule overlap', 'The assignee already has an unfinished task in that interval.'],
        'assignment_ineligible' => [409, 'Assignment ineligible', 'The membership is not eligible for this assignment.'],
        'duplicate_email' => [409, 'Duplicate email', 'A user with this email is already registered.'],
        'duplicate_name' => [409, 'Duplicate name', 'A role with this name already exists.'],
        'duplicate_membership' => [409, 'Duplicate membership', 'The organisation already has a membership or invitation for this email.'],
        'last_administrator' => [409, 'Last Administrator', 'At least one active Administrator must remain.'],
        'idempotency_key_conflict' => [409, 'Idempotency key conflict', 'The key was used with different report criteria.'],
        'report_not_ready' => [409, 'Report not ready', 'The report is not ready for download.'],
        'attachment_too_large' => [413, 'Attachment too large', 'The file exceeds 10000000 bytes.'],
        'unsupported_media_type' => [415, 'Unsupported media type', 'The request or file media type is unsupported.'],
        'validation_failed' => [422, 'Validation failed', 'One or more request fields are invalid.'],
        'internal_error' => [500, 'Internal error', 'An unexpected error occurred.'],
        'service_unavailable' => [503, 'Service unavailable', 'The service is temporarily unavailable.'],
    ];

    public function __construct(private readonly string $type, private readonly array $errors = [])
    {
        parent::__construct($type);
    }

    public static function field(string $location, string $pointer, string $code): array
    {
        return compact('location', 'pointer', 'code') + ['detail' => match ($code) {
            'required' => 'Supply this field.',
            'unknown_field' => 'This field is not declared.',
            'duplicate' => 'Supply this parameter once.',
            'invalid_type' => 'Use the declared type.',
            'out_of_range' => 'Use a value within the allowed bounds.',
            'invalid_value' => 'Use an allowed value.',
            'invalid_combination' => 'Supply a permitted combination of fields.',
            default => 'Use the declared format.',
        }];
    }

    public function response(): JsonResponse
    {
        [$status, $title, $detail] = self::TYPES[$this->type];
        $type = 'https://tlb-labs.github.io/web-benchmark/problems/'.$this->type;
        $body = compact('type', 'title', 'status', 'detail');
        if ($this->errors) {
            $errors = $this->errors;
            usort($errors, fn ($a, $b) => strcmp($a['location'], $b['location'])
                ?: strcmp($a['code'], $b['code'])
                ?: strcmp($a['pointer'], $b['pointer']));
            $body['errors'] = $errors;
        }

        $headers = ['Content-Type' => 'application/problem+json'];
        if ($status === 401) {
            $headers['WWW-Authenticate'] = 'Bearer';
        }

        return response()->json($body, $status, $headers);
    }

    public static function fromStorage(FilesystemException $error): self
    {
        $cause = $error->getPrevious();
        $temporary = $cause instanceof AwsException && (
            $cause->isConnectionError() || $cause->getStatusCode() >= 500 || $cause->getStatusCode() === 429
        );

        return new self($temporary ? 'service_unavailable' : 'internal_error');
    }
}
