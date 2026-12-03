<?php

namespace App\Providers;

use App\Models\Attachment;
use App\Models\Comment;
use App\Models\Organisation;
use App\Models\Token;
use App\Policies\ContributionPolicy;
use App\Policies\OrganisationPolicy;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\Gate;
use Illuminate\Support\ServiceProvider;
use Laravel\Sanctum\Sanctum;

final class AppServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        $this->app['config']->set('database.connections.pgsql.url', env('WB_DATABASE_URL'));
        $this->app['config']->set('filesystems.disks.attachments', [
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
        ]);
        $this->app['config']->set('auth.guards.sanctum', ['driver' => 'sanctum', 'provider' => 'users']);
    }

    public function boot(): void
    {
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
