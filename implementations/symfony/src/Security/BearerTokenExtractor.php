<?php

declare(strict_types=1);

namespace App\Security;

use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Security\Http\AccessToken\AccessTokenExtractorInterface;

final class BearerTokenExtractor implements AccessTokenExtractorInterface
{
    public function extractAccessToken(Request $request): ?string
    {
        $headers = $request->headers->all('authorization');

        return count($headers) === 1 && preg_match('/\A(?i:Bearer) +([A-Za-z0-9_-]{42}[AEIMQUYcgkosw048])\z/', $headers[0], $matches)
            ? $matches[1] : null;
    }
}
