<?php

declare(strict_types=1);

namespace App\Http\Payload;

use App\Entity\PermissionName;
use App\Http\Parameters;
use ArrayObject;
use Closure;
use Symfony\Component\Validator\Constraint;
use Symfony\Component\Validator\Constraints as Assert;
use Symfony\Component\Validator\Context\ExecutionContextInterface;

final readonly class Fields
{
    public function __construct(private string $inventory)
    {
    }

    public static function name(int $maximum = 120): Constraint
    {
        return self::checked('string', static fn (string $value): ?string => match (true) {
            mb_strlen($value) > $maximum || $value === '' => 'out_of_range',
            preg_match('/[\x{0000}-\x{001F}\x{007F}-\x{009F}]/u', $value) === 1,
            preg_match('/[^\p{Z}\x{0009}-\x{000D}\x{0085}]/u', $value) !== 1 => 'invalid_format',
            default => null,
        });
    }

    public static function email(): Constraint
    {
        return self::checked('string', static function (string $value): ?string {
            $atom = "[a-z0-9!#\$%&'*+/=?^_`{|}~-]+";
            $label = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?';

            return match (true) {
                strlen($value) > 254 => 'out_of_range',
                preg_match('@\A(?=.{1,64}\\@)'.$atom.'(?:\.'.$atom.')*\\@(?:'.$label.'\.)+'.$label.'\z@', $value) !== 1 => 'invalid_format',
                default => null,
            };
        });
    }

    public static function password(): Constraint
    {
        return self::checked('string', static fn (string $value): ?string => match (true) {
            mb_strlen($value) < 8 || mb_strlen($value) > 64 || strlen($value) > 72 => 'out_of_range',
            str_contains($value, "\0") => 'invalid_format',
            default => null,
        });
    }

    public static function choice(array $choices): Constraint
    {
        return self::checked('string', static fn (string $value): ?string =>
            in_array($value, $choices, true) ? null : 'invalid_value');
    }

    public function timeZone(): Constraint
    {
        return self::checked('string', function (string $value): ?string {
            if (strlen($value) > 64) {
                return 'out_of_range';
            }
            if (!preg_match('~\A[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*\z~', $value)) {
                return 'invalid_format';
            }

            $zones = file($this->inventory, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES);

            return in_array($value, $zones, true) ? null : 'invalid_value';
        });
    }

    public static function version(): Constraint
    {
        return self::checked('integer', static fn (int $value): ?string =>
            $value < 1 || $value > 2147483647 ? 'out_of_range' : null);
    }

    public static function id(): Constraint
    {
        return self::checked('string', Parameters::idError(...));
    }

    public static function permissions(): Constraint
    {
        return new Assert\Sequentially([
            new Assert\NotNull(),
            new Assert\Type('array'),
            new Assert\Callback(static function (array $values, ExecutionContextInterface $context): void {
                $seen = [];
                foreach ($values as $index => $value) {
                    $code = match (true) {
                        !is_string($value) => 'invalid_type',
                        PermissionName::tryFrom($value) === null => 'invalid_value',
                        isset($seen[$value]) => 'duplicate',
                        default => null,
                    };
                    if ($code !== null) {
                        $context->buildViolation($code)->atPath('['.$index.']')->setCode($code)->addViolation();
                    } else {
                        $seen[$value] = true;
                    }
                }
            }),
        ]);
    }

    public static function object(array $fields): Constraint
    {
        return new Assert\Sequentially([
            new Assert\NotNull(),
            new Assert\Type(ArrayObject::class),
            new Assert\Collection(fields: $fields),
        ]);
    }

    private static function checked(string $type, Closure $check): Constraint
    {
        return new Assert\Sequentially([
            new Assert\NotNull(),
            new Assert\Type($type),
            new Assert\Callback(static function (mixed $value, ExecutionContextInterface $context) use ($check): void {
                if (($code = $check($value)) !== null) {
                    $context->buildViolation($code)->setCode($code)->addViolation();
                }
            }),
        ]);
    }
}
