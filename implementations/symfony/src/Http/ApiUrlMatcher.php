<?php

declare(strict_types=1);

namespace App\Http;

use Symfony\Component\Routing\Matcher\CompiledUrlMatcher;

final class ApiUrlMatcher extends CompiledUrlMatcher
{
    public function match(string $pathinfo): array
    {
        // Symfony decodes the entire path for routing. Keep escaped slashes
        // inside their segment so the ID validator can reject them after auth.
        return parent::match(str_ireplace('%2f', '%252F', $pathinfo));
    }
}
