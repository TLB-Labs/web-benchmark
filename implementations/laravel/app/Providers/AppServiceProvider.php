<?php

namespace App\Providers;

use App\Jobs\GenerateReport;
use App\Models\Attachment;
use App\Models\Comment;
use App\Models\Organisation;
use App\Models\Token;
use App\Policies\ContributionPolicy;
use App\Policies\OrganisationPolicy;
use App\Queue\DurableHorizonConnector;
use App\Queue\FailedJobs;
use App\Support\FrankenPhpSocketInspector;
use App\Support\WorkerReadiness;
use Illuminate\Http\Request;
use Illuminate\Queue\QueueManager;
use Illuminate\Support\Facades\Gate;
use Illuminate\Support\Facades\Queue;
use Illuminate\Support\ServiceProvider;
use Laravel\Horizon\Horizon;
use Laravel\Octane\FrankenPhp\ServerProcessInspector;
use Laravel\Octane\FrankenPhp\ServerStateFile;
use Laravel\Octane\OctaneServiceProvider;
use Laravel\Sanctum\Sanctum;

final class AppServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        if ($socket = $this->app['config']->get('octane.admin_socket')) {
            $this->app->register(OctaneServiceProvider::class);
            $this->app->bind(ServerProcessInspector::class, fn ($app) => new FrankenPhpSocketInspector(
                $app->make(ServerStateFile::class), $socket,
            ));
        }

        $this->app['config']->set('database.connections.pgsql.url', env('WB_DATABASE_URL'));
        $this->app['config']->set('database.redis.default.url', env('WB_REDIS_URL'));
        if (($processes = env('HORIZON_MAX_PROCESSES')) !== null) {
            $this->app['config']->set('horizon.defaults.jobs.maxProcesses', (int) $processes);
        }
        Horizon::use(config('horizon.use'));
        $s3 = [
            'driver' => 's3',
            'key' => env('WB_S3_ACCESS_KEY_ID'),
            'secret' => env('WB_S3_SECRET_ACCESS_KEY'),
            'region' => env('WB_S3_REGION'),
            'bucket' => env('WB_S3_BUCKET'),
            'endpoint' => env('WB_S3_ENDPOINT'),
            'use_path_style_endpoint' => env('WB_S3_FORCE_PATH_STYLE', true),
            'stream_reads' => true,
            'visibility' => 'private',
            'throw' => true,
            'http' => ['connect_timeout' => 1, 'timeout' => 3, 'read_timeout' => 3],
            'retries' => 0,
        ];
        $this->app['config']->set('filesystems.disks.attachments', $s3);
        $this->app['config']->set('filesystems.disks.reports', array_replace($s3, [
            'http' => array_replace($s3['http'], ['timeout' => 125]),
        ]));
        $this->app['config']->set('auth.guards.sanctum', ['driver' => 'sanctum', 'provider' => 'users']);
        $this->callAfterResolving(QueueManager::class, function (QueueManager $manager): void {
            $manager->addConnector('durable-horizon', fn () => new DurableHorizonConnector($this->app['redis']));
        });
        $this->app->extend('queue.failer', function ($failer, $app): FailedJobs {
            $config = $app['config']['queue.failed'];

            return new FailedJobs($app['db'], $config['database'], $config['table']);
        });
    }

    public function boot(): void
    {
        if (($path = env('WB_WORKER_READY_FILE')) !== null) {
            Queue::looping(static function () use ($path): void {
                static $published = false;
                if (! $published) {
                    WorkerReadiness::publish($path);
                    $published = true;
                }
            });
        }

        Queue::createPayloadUsing(static function ($connection, $queue, $payload): array {
            $job = $payload['data']['command'] ?? null;

            return $job instanceof GenerateReport
                ? ['report' => ['organisation' => $job->organisation, 'id' => $job->reportId]]
                : [];
        });

        Horizon::auth(fn () => false);
        Gate::policy(Organisation::class, OrganisationPolicy::class);
        Gate::policy(Comment::class, ContributionPolicy::class);
        Gate::policy(Attachment::class, ContributionPolicy::class);
        Sanctum::usePersonalAccessTokenModel(Token::class);
        Sanctum::getAccessTokenFromRequestUsing(function (Request $request): ?string {
            $headers = $request->headers->all('authorization');

            return count($headers) === 1
                && preg_match('/\A(?i:Bearer) +([A-Za-z0-9_-]{42}[AEIMQUYcgkosw048])\z/D', $headers[0], $match)
                ? $match[1] : null;
        });
        Sanctum::authenticateAccessTokensUsing(
            fn (Token $token, bool $valid): bool => $valid && $token->expires_at->isFuture()
        );
    }
}
