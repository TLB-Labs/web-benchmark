<?php

declare(strict_types=1);

namespace App\Doctrine;

use Doctrine\ORM\QueryBuilder;

final class Page
{
    public static function read(QueryBuilder $query, string $alias, array $parameters, ?QueryBuilder $countQuery = null): array
    {
        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);
        $total = (int) (clone ($countQuery ?? $query))->select('COUNT('.$alias.'.id)')->resetDQLPart('orderBy')
            ->getQuery()->getSingleScalarResult();
        $items = $offset >= $total ? [] : $query->setFirstResult($offset)->setMaxResults($limit)->getQuery()->getResult();

        return compact('items', 'offset', 'limit', 'total');
    }
}
