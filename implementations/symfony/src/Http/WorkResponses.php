<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Generator\UrlGeneratorInterface;

final readonly class WorkResponses
{
    public function __construct(private UrlGeneratorInterface $router)
    {
    }

    public function created(?array $body, string $route, string $idParameter, int $organisationId): Response
    {
        if ($body === null) {
            return new class ('', 201) extends Response {
                // Let HttpFoundation prepare this 201 without a body or media type.
                public function isEmpty(): bool
                {
                    return true;
                }
            };
        }

        $location = $this->router->generate($route, ['organisationId' => $organisationId, $idParameter => $body['id']]);

        return new JsonResponse($body, 201, ['Location' => $location]);
    }

    public static function updated(?array $body): Response
    {
        return $body === null ? new Response(status: 204) : new JsonResponse($body);
    }
}
