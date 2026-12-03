<?php

declare(strict_types=1);

namespace App\Controller;

use App\Http\Problem;
use Doctrine\DBAL\Connection;
use Doctrine\DBAL\Exception;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\Routing\Attribute\Route;

final class ReadinessController
{
    #[Route('/_bench/live', methods: ['GET'])]
    public function live(): Response
    {
        return new Response(status: 204);
    }

    #[Route('/_bench/ready', methods: ['GET'])]
    public function ready(Connection $database): Response
    {
        try {
            $database->fetchOne('SELECT 1');
        } catch (Exception) {
            return (new Problem('service_unavailable'))->response();
        }

        return new Response(status: 204);
    }
}
