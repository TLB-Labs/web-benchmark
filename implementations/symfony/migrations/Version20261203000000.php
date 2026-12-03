<?php

declare(strict_types=1);

namespace App\Migrations;

use Doctrine\DBAL\Schema\Schema;
use Doctrine\Migrations\AbstractMigration;

final class Version20261203000000 extends AbstractMigration
{
    public function getDescription(): string
    {
        return 'Persist started Messenger attempts, including starts interrupted by a process kill.';
    }

    public function up(Schema $schema): void
    {
        $this->addSql('CREATE TABLE job_attempts (
            id uuid PRIMARY KEY,
            starts smallint NOT NULL DEFAULT 0 CHECK (starts BETWEEN 0 AND 3),
            settled boolean NOT NULL DEFAULT false
        )');
    }

    public function down(Schema $schema): void
    {
        $this->addSql('DROP TABLE job_attempts');
    }
}
