<?php

declare(strict_types=1);

use Doctrine\Bundle\DoctrineBundle\DoctrineBundle;
use Doctrine\Bundle\MigrationsBundle\DoctrineMigrationsBundle;
use Doctrine\ORM\Mapping\JoinColumnMapping;
use Doctrine\ORM\Tools\SchemaTool;
use Doctrine\ORM\Tools\SchemaValidator;
use Prototype\Entity\Attachment;
use Prototype\Entity\Comment;
use Prototype\Entity\Task;
use Prototype\Entity\WorkOrder;
use Prototype\Timestamp;
use Symfony\Bundle\FrameworkBundle\Console\Application;
use Symfony\Bundle\FrameworkBundle\FrameworkBundle;
use Symfony\Bundle\FrameworkBundle\Kernel\MicroKernelTrait;
use Symfony\Component\Console\Input\ArrayInput;
use Symfony\Component\Console\Output\ConsoleOutput;
use Symfony\Component\DependencyInjection\Loader\Configurator\ContainerConfigurator;
use Symfony\Component\HttpKernel\Kernel;

require __DIR__.'/common.php';
require __DIR__.'/DoctrineEntities/Entities.php';
require __DIR__.'/DoctrineEntities/Timestamp.php';
require __DIR__.'/DoctrineMigrations/Version20261203000000.php';

final class PrototypeKernel extends Kernel
{
    use MicroKernelTrait;

    public function getProjectDir(): string
    {
        return '/app';
    }

    public function registerBundles(): iterable
    {
        yield new FrameworkBundle();
        yield new DoctrineBundle();
        yield new DoctrineMigrationsBundle();
    }

    private function configureContainer(ContainerConfigurator $container): void
    {
        $container->extension('framework', ['secret' => 'local-prototype']);
        $container->extension('doctrine', [
            'dbal' => [
                'driver' => 'pdo_pgsql', 'server_version' => '18.7.0', 'host' => 'postgres', 'dbname' => getenv('PGDATABASE'),
                'user' => 'postgres', 'password' => 'prototype', 'types' => ['timestamp6' => Timestamp::class],
                'mapping_types' => ['timestamptz' => 'timestamp6'],
            ],
            'orm' => ['mappings' => ['prototype' => [
                'type' => 'attribute', 'dir' => __DIR__.'/DoctrineEntities',
                'prefix' => 'Prototype\\Entity', 'is_bundle' => false,
            ]]],
        ]);
        $container->extension('doctrine_migrations', [
            'migrations' => [Prototype\Migrations\Version20261203000000::class],
        ]);
    }
}

echo 'PHP '.PHP_VERSION.', Symfony '.Kernel::VERSION.', Doctrine ORM '.Composer\InstalledVersions::getPrettyVersion('doctrine/orm')
    .', DBAL '.Composer\InstalledVersions::getPrettyVersion('doctrine/dbal')."\n";
$kernel = new PrototypeKernel('prod', false);
$application = new Application($kernel);
$application->setAutoExit(false);
$output = new ConsoleOutput();
$migration = new ArrayInput(['command' => 'doctrine:migrations:migrate', '--no-interaction' => true]);
$migration->setInteractive(false);
check($application->run($migration, $output) === 0, 'migration command');
$em = $kernel->getContainer()->get('doctrine')->getManager();

$validator = new SchemaValidator($em);
$taskMetadata = clone $em->getClassMetadata(Task::class);
$taskMetadata->associationMappings['workOrder'] = clone $taskMetadata->associationMappings['workOrder'];
$taskMetadata->associationMappings['workOrder']->joinColumns[] = JoinColumnMapping::fromMappingArray([
    'name' => 'organisation_id', 'referencedColumnName' => 'organisation_id', 'nullable' => false,
]);
$errors = $validator->validateClass($taskMetadata);
check($errors !== [], 'composite relation probe expected validation failure');
echo 'Composite relation validation: '.implode(' ', $errors)."\n";

$validation = new ArrayInput(['command' => 'doctrine:schema:validate']);
$validation->setInteractive(false);
echo 'Schema validate exit: '.$application->run($validation, $output)."\n";
$metadata = $em->getMetadataFactory()->getAllMetadata();
$drift = (new SchemaTool($em))->getUpdateSchemaSql($metadata);
echo 'SchemaTool proposed SQL (unapplied):'."\n".implode("\n", $drift)."\n";

$order = $em->getRepository(WorkOrder::class)->findOneBy(['organisationId' => ORGANISATION, 'id' => WORK_ORDER]);
$task = new Task();
$task->organisationId = ORGANISATION;
$task->title = 'Inspect';
$task->createdAt = new DateTimeImmutable(INSTANT);
$task->workOrder = $order;

$comment = new Comment();
$comment->organisationId = ORGANISATION;
$comment->authorMembershipId = MEMBER;
$comment->body = 'Task note';
$comment->task = $task;

$orderComment = new Comment();
$orderComment->organisationId = ORGANISATION;
$orderComment->authorMembershipId = MEMBER;
$orderComment->body = 'Work order note';
$orderComment->workOrder = $order;

$attachment = new Attachment();
$attachment->organisationId = ORGANISATION;
$attachment->uploaderMembershipId = MEMBER;
$attachment->task = $task;
$attachment->objectKey = 'task-file';

foreach ([$task, $comment, $orderComment, $attachment] as $record) {
    $em->persist($record);
}
$em->flush();
$em->clear();

$loadedTask = $em->find(Task::class, $task->id);
check($loadedTask->workOrder->id === WORK_ORDER && $loadedTask->workOrder->title === 'Repair', 'task work order');
check($loadedTask->createdAt->format('u') === '123456', 'fractional timestamp');
check($em->find(Comment::class, $comment->id)->task->id === $task->id, 'comment task');
check($em->find(Attachment::class, $attachment->id)->task->id === $task->id, 'attachment task');
$em->clear();
$order = $em->createQuery('SELECT o, t, c, tc FROM '.WorkOrder::class.' o '
    .'LEFT JOIN o.tasks t LEFT JOIN o.comments c LEFT JOIN t.comments tc '
    .'WHERE o.organisationId = :org AND o.id = :id')
    ->setParameter('org', ORGANISATION)->setParameter('id', WORK_ORDER)->getSingleResult();
check($order->tasks->count() === 1 && $order->tasks->first()->id === $task->id, 'work order tasks');
check($order->tasks->first()->comments->count() === 1 && $order->tasks->first()->comments->first()->body === 'Task note', 'task comments');
check($order->comments->count() === 1 && $order->comments->first()->body === 'Work order note', 'work order comments');
echo "PASS association writes and reads, DQL fetch joins, task ID $task->id\n";
