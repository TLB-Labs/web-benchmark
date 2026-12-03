<?php

namespace App\Http\Controllers;

use App\Actions\WorkChanges;
use App\Http\Requests\AttachmentUpload;
use App\Http\Resources\AttachmentResource;
use App\Http\Responses\AttachmentDownload;
use App\Models\Attachment;
use App\Models\Contribution;
use App\Models\Membership;
use App\Support\AttachmentObjects;
use App\Support\ContributionPages;
use App\Support\MembershipWriteLocks;
use App\Support\QueryParameters;
use App\Support\WorkParent;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Gate;
use Illuminate\Support\Str;
use Symfony\Component\HttpFoundation\Response;

final class AttachmentController
{
    public function index(Request $request): JsonResponse
    {
        return ContributionPages::response($request, Attachment::class, AttachmentResource::class);
    }

    public function store(AttachmentUpload $request, AttachmentObjects $objects): JsonResponse
    {
        $actor = $request->attributes->get(Membership::class);
        $parentType = WorkParent::from($request->validated('parentType'));
        $parentId = $request->validated('parentId');
        $parent = $parentType->resolve($actor, $parentId);
        WorkParent::requireWritable($parent);

        $file = $request->validated('file');
        $attachment = new Attachment;
        $attachment->object_key = "attachments/{$actor->organisation_id}/".Str::uuid();
        $attachment->file_name = $file->getClientOriginalName();
        $attachment->media_type = $request->mediaType;
        $attachment->size_bytes = $file->getSize();
        $objects->write($attachment->object_key, $file, $attachment->media_type);

        // Do not hold the organisation lock while writing bytes to RustFS.
        // If this transaction fails, the object is unused and no metadata is published.
        return DB::transaction(function () use ($request, $actor, $parentType, $parentId, $attachment): JsonResponse {
            MembershipWriteLocks::organisation($actor->organisation_id);
            $actor = Membership::activeFor($request->user(), (string) $actor->organisation_id);
            Gate::authorize('create', [Attachment::class, $actor]);
            $parent = $parentType->resolve($actor, $parentId);
            WorkParent::requireWritable($parent);
            (new WorkChanges($actor))->addContribution($attachment, $parentType, $parent);

            return (new AttachmentResource($attachment->load('member.user')))->response()->setStatusCode(201)
                ->header('Location', "/organisations/{$actor->organisation_id}/attachments/{$attachment->id}");
        });
    }

    public function show(Request $request, AttachmentObjects $objects): AttachmentDownload
    {
        QueryParameters::read($request);
        $attachment = $request->attributes->get(Contribution::class);

        return new AttachmentDownload($attachment, $objects->read($attachment));
    }

    public function destroy(Request $request): Response
    {
        $actor = $request->attributes->get(Membership::class);
        $attachment = $request->attributes->get(Contribution::class);
        $parent = $request->attributes->get(WorkParent::class);
        Gate::authorize('delete', [$attachment, $actor]);
        QueryParameters::read($request);
        WorkParent::requireWritable($parent);
        (new WorkChanges($actor))->deleteContribution($attachment, $parent);

        return response()->noContent();
    }
}
