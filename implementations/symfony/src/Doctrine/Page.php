<?php

declare(strict_types=1);

namespace App\Doctrine;

use Doctrine\ORM\QueryBuilder;

final class Page
{
    public static function read(QueryBuilder $query, string $alias, array $parameters): array
    {
        $offset = (int) ($parameters['offset'] ?? 0);
        $limit = (int) ($parameters['limit'] ?? 25);
        $total = (int) (clone $query)->select('COUNT('.$alias.'.id)')->resetDQLPart('orderBy')
            ->getQuery()->getSingleScalarResult();
        $items = $offset >= $total ? [] : $query->setFirstResult($offset)->setMaxResults($limit)->getQuery()->getResult();

        return compact('items', 'offset', 'limit', 'total');
    }
}
