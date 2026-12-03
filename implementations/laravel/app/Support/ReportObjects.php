<?php

namespace App\Support;

use App\Models\Report;
use Illuminate\Support\Facades\Storage;
use Illuminate\Support\Str;
use League\Flysystem\FilesystemException;
use Symfony\Component\HttpFoundation\StreamedResponse;
use Throwable;

final class ReportObjects
{
    private const MEDIA_TYPE = 'text/csv; charset=utf-8';

    public function write(Report $report, $stream): string
    {
        $key = "reports/{$report->organisation_id}/{$report->id}/".Str::uuid().'.csv';
        rewind($stream);
        Storage::disk('reports')->writeStream($key, $stream, [
            'ContentType' => self::MEDIA_TYPE, 'mup_threshold' => PHP_INT_MAX,
        ]);

        return $key;
    }

    public function download(Report $report): StreamedResponse
    {
        try {
            $stream = Storage::disk('reports')->readStream($report->object_key);
        } catch (FilesystemException $error) {
            throw Problem::fromStorage($error);
        }

        try {
            $first = fread($stream, 1);
            if ($first === false || $first === '') {
                throw new Problem('service_unavailable');
            }
        } catch (Throwable) {
            fclose($stream);

            throw new Problem('service_unavailable');
        }

        return response()->stream(static function () use ($stream, $first): void {
            try {
                echo $first;
                fpassthru($stream);
            } catch (Throwable $error) {
                report($error);
            } finally {
                fclose($stream);
            }
        }, 200, [
            'Content-Type' => self::MEDIA_TYPE,
            'Content-Disposition' => "attachment; filename=\"report-{$report->id}.csv\"",
        ]);
    }
}
