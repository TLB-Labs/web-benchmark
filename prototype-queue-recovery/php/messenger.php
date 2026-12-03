<?php

use Doctrine\DBAL\DriverManager;
use Psr\Container\ContainerInterface;
use Symfony\Component\Console\Application;
use Symfony\Component\Console\Input\ArrayInput;
use Symfony\Component\EventDispatcher\EventDispatcher;
use Symfony\Component\Messenger\Bridge\Doctrine\Transport\Connection;
use Symfony\Component\Messenger\Bridge\Doctrine\Transport\DoctrineTransport;
use Symfony\Component\Messenger\Command\ConsumeMessagesCommand;
use Symfony\Component\Messenger\Envelope;
use Symfony\Component\Messenger\EventListener\SendFailedMessageForRetryListener;
use Symfony\Component\Messenger\EventListener\SendFailedMessageToFailureTransportListener;
use Symfony\Component\Messenger\Handler\HandlersLocator;
use Symfony\Component\Messenger\MessageBus;
use Symfony\Component\Messenger\Middleware\HandleMessageMiddleware;
use Symfony\Component\Messenger\Retry\MultiplierRetryStrategy;
use Symfony\Component\Messenger\RoutableMessageBus;
use Symfony\Component\Messenger\Transport\Serialization\PhpSerializer;

require __DIR__.'/vendor/autoload.php';
require __DIR__.'/ProbeEvents.php';

final readonly class MessengerProbe
{
    public function __construct(public string $key, public int $seconds, public bool $fail) {}
}

final readonly class Services implements ContainerInterface
{
    public function __construct(private array $services = []) {}
    public function get(string $id): mixed { return $this->services[$id]; }
    public function has(string $id): bool { return isset($this->services[$id]); }
}

$driver = DriverManager::getConnection([
    'driver' => 'pdo_pgsql', 'host' => 'pg', 'dbname' => 'probe',
    'user' => 'probe', 'password' => 'probe',
]);
$serializer = new PhpSerializer();
$queue = new DoctrineTransport(new Connection([
    'queue_name' => 'work',
    'redeliver_timeout' => (int) getenv('REDELIVER_TIMEOUT'),
], $driver), $serializer);
$failed = new DoctrineTransport(new Connection(['queue_name' => 'failed'], $driver), $serializer);

switch ($argv[1]) {
    case 'setup':
        $queue->setup();
        break;
    case 'enqueue':
        $queue->send(new Envelope(new MessengerProbe($argv[2], (int) $argv[3], $argv[4] === '1')));
        break;
    case 'status':
        $rows = $driver->fetchAllAssociative("select body from messenger_messages where queue_name = 'failed'");
        foreach ($rows as $row) {
            if ($serializer->decode($row)->getMessage()->key === $argv[2]) {
                echo "failed\n";
                exit;
            }
        }
        echo "no failed record\n";
        break;
    case 'work':
        $bus = new MessageBus([new HandleMessageMiddleware(new HandlersLocator([
            MessengerProbe::class => [static function (MessengerProbe $probe): void {
                ProbeEvents::run($probe->key, $probe->seconds, $probe->fail, getenv('DURABLE_ATTEMPTS') === '1');
            }],
        ]))]);
        $events = new EventDispatcher();
        $events->addSubscriber(new SendFailedMessageForRetryListener(
            new Services(['work' => $queue]),
            new Services(['work' => new MultiplierRetryStrategy(2, 2000, 1, 0, 0)]),
        ));
        $events->addSubscriber(new SendFailedMessageToFailureTransportListener(new Services(['work' => $failed])));
        $console = new Application();
        $console->addCommand(new ConsumeMessagesCommand(
            new RoutableMessageBus(new Services(), $bus), new Services(['work' => $queue]),
            $events, receiverNames: ['work'],
        ));
        $args = ['command' => 'messenger:consume', 'receivers' => ['work'], '--sleep' => 1];
        if ((int) getenv('KEEPALIVE') > 0) {
            $args['--keepalive'] = (int) getenv('KEEPALIVE');
        }
        $console->run(new ArrayInput($args));
        break;
}
