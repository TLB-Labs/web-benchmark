<?php

declare(strict_types=1);

namespace App\Http;

use Doctrine\DBAL\Exception\ConnectionException;
use Doctrine\DBAL\Exception\RetryableException;
use Symfony\Component\EventDispatcher\Attribute\AsEventListener;
use Symfony\Component\HttpFoundation\Response;
use Symfony\Component\HttpKernel\Event\ExceptionEvent;
use Symfony\Component\HttpKernel\Event\RequestEvent;
use Symfony\Component\HttpKernel\Exception\BadRequestHttpException;
use Symfony\Component\HttpKernel\Exception\MethodNotAllowedHttpException;
use Symfony\Component\HttpKernel\Exception\NotFoundHttpException;
use Symfony\Component\Security\Core\Exception\AccessDeniedException;
use Symfony\Component\Security\Core\Exception\AuthenticationException;
use Symfony\Component\Validator\Exception\ValidationFailedException;

final readonly class ProblemSubscriber
{
    public function __construct(private InputProblems $inputs, private InputAccess $access)
    {
    }

    #[AsEventListener(priority: 33)]
    public function rejectEncodedSlash(RequestEvent $event): void
    {
        // Decoding a slash must not turn an item URI into a different API route.
        if (stripos($event->getRequest()->getPathInfo(), '%2f') !== false) {
            $event->setResponse((new Problem('not_found'))->response());
        }
    }

    #[AsEventListener(priority: 64)]
    public function onException(ExceptionEvent $event): void
    {
        $error = $event->getThrowable();
        if ($error instanceof AuthenticationException || $error instanceof AccessDeniedException) {
            // The firewall decides whether to start authentication or deny access.
            return;
        }
        if ($error instanceof MethodNotAllowedHttpException) {
            $event->setResponse(new Response(status: 405, headers: $error->getHeaders()));

            return;
        }

        $request = $event->getRequest();
        $previous = $error->getPrevious();
        $problem = match (true) {
            $error instanceof Problem => $error,
            $error instanceof NotFoundHttpException => new Problem('not_found'),
            $previous instanceof ValidationFailedException => $this->inputs->validation($previous, $request),
            $error instanceof BadRequestHttpException => new Problem('malformed_request'),
            $error instanceof ConnectionException, $error instanceof RetryableException => new Problem('service_unavailable'),
            default => new Problem('internal_error'),
        };

        if ($request->attributes->getBoolean('_mapping_input') && in_array($problem->getMessage(),
            ['malformed_request', 'invalid_parameters', 'unsupported_media_type', 'validation_failed'], true)) {
            try {
                $this->access->requireVisible($request, $problem->getMessage() === 'unsupported_media_type');
            } catch (Problem $denied) {
                $problem = $denied;
            } catch (ConnectionException|RetryableException $unavailable) {
                $error = $unavailable;
                $problem = new Problem('service_unavailable');
            }
        }

        if (in_array($problem->getMessage(), ['internal_error', 'service_unavailable'], true)) {
            $requestId = $request->headers->get('X-Request-Id', '');
            $record = [
                'timestamp' => gmdate(DATE_ATOM),
                'level' => 'error',
                'event' => $problem->getMessage(),
                'exception' => $error::class,
                'source' => basename($error->getFile()).':'.$error->getLine(),
                'requestId' => preg_match('/\A[a-f0-9]{32}\z/', $requestId) ? $requestId : null,
            ];
            file_put_contents('php://stderr', json_encode($record, JSON_THROW_ON_ERROR)."\n");
        }
        $event->setResponse($problem->response());
    }
}
