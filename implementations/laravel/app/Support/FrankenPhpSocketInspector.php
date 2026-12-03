<?php

namespace App\Support;

use Illuminate\Http\Client\ConnectionException;
use Illuminate\Http\Client\PendingRequest;
use Illuminate\Support\Facades\Http;
use Laravel\Octane\FrankenPhp\ServerProcessInspector;
use Laravel\Octane\FrankenPhp\ServerStateFile;

final class FrankenPhpSocketInspector extends ServerProcessInspector
{
    private const CONFIG = '/config/apps/frankenphp';

    public function __construct(ServerStateFile $state, private readonly string $socket)
    {
        parent::__construct($state);
    }

    public function serverIsRunning(): bool
    {
        try {
            return isset($this->serverStateFile->read()['masterProcessId'])
                && $this->admin()->get(self::CONFIG)->successful();
        } catch (ConnectionException) {
            return false;
        }
    }

    public function reloadServer(): void
    {
        try {
            $config = $this->admin()->get(self::CONFIG);
            if ($config->successful()) {
                $this->admin()
                    ->withBody($config->body(), 'application/json')
                    ->withHeaders(['Cache-Control' => 'must-revalidate'])
                    ->patch(self::CONFIG);
            }
        } catch (ConnectionException) {
            // Octane treats an unreachable admin endpoint as stopped.
        }
    }

    public function stopServer(): bool
    {
        try {
            return $this->admin()->post('/stop')->successful();
        } catch (ConnectionException) {
            return false;
        }
    }

    private function admin(): PendingRequest
    {
        return Http::baseUrl('http://localhost')
            ->withOptions(['curl' => [CURLOPT_UNIX_SOCKET_PATH => $this->socket]])
            ->connectTimeout(1)
            ->timeout(30);
    }
}
