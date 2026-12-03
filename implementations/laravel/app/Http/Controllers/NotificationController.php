<?php

namespace App\Http\Controllers;

use App\Http\Requests\Fields;
use App\Http\Requests\MarkNotificationsRead;
use App\Http\Resources\NotificationResource;
use App\Models\Membership;
use App\Models\Notification;
use App\Support\QueryParameters;
use App\Support\WorkPages;
use Carbon\CarbonImmutable;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Symfony\Component\HttpFoundation\Response;

final class NotificationController
{
    public function index(Request $request): JsonResponse
    {
        $recipient = $request->attributes->get(Membership::class);
        $parameters = QueryParameters::read($request, WorkPages::pagination() + [
            'read' => fn ($value) => Fields::enum($value, ['true', 'false']),
        ]);
        $query = Notification::query()->forRecipient($recipient)->with(['actor.user', 'events']);
        if (isset($parameters['read'])) {
            $query->whereNull('read_at', not: $parameters['read'] === 'true');
        }

        return WorkPages::page(
            $query->orderByDesc('created_at')->orderByRaw('id::text COLLATE "C"'),
            $parameters, NotificationResource::collection(...),
        );
    }

    public function markRead(MarkNotificationsRead $request): Response
    {
        $recipient = $request->attributes->get(Membership::class);
        $query = Notification::query()->forRecipient($recipient)->whereNull('read_at');
        if (($id = $request->route('notificationId')) !== null) {
            $query->whereKey($id);
        }

        // One statement defines which unread notifications were present in the snapshot.
        $now = CarbonImmutable::now('UTC')->format('Y-m-d H:i:s.uP');
        $query->update(['read_at' => $now, 'updated_at' => $now]);

        return response()->noContent();
    }
}
