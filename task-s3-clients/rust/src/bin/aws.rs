use anyhow::{Result, ensure};
use aws_sdk_s3::{
    Client,
    config::{RequestChecksumCalculation, ResponseChecksumValidation},
    primitives::ByteStream,
    types::ChecksumAlgorithm,
};
use futures_util::stream;
use s3_clients::{env, io_error, key, verify};

#[tokio::main]
async fn main() -> Result<()> {
    let mode = std::env::args().nth(1).expect("checksum mode");
    let shared = aws_config::load_defaults(aws_config::BehaviorVersion::latest()).await;
    let mut config = aws_sdk_s3::config::Builder::from(&shared)
        .endpoint_url(env("S3_ENDPOINT"))
        .force_path_style(true);
    config = match mode.as_str() {
        "when_supported" => config
            .request_checksum_calculation(RequestChecksumCalculation::WhenSupported)
            .response_checksum_validation(ResponseChecksumValidation::WhenSupported),
        "when_required" => config
            .request_checksum_calculation(RequestChecksumCalculation::WhenRequired)
            .response_checksum_validation(ResponseChecksumValidation::WhenRequired),
        _ => config,
    };
    let client = Client::from_conf(config.build());
    let bucket = env("S3_BUCKET");
    let key = key("rust-aws", &mode);
    println!("aws-sdk-s3 1.163.0 mode={mode} key={key}");
    let body = ByteStream::from_path(env("S3_FILE")).await?;
    let mut request = client.put_object().bucket(&bucket).key(&key).body(body);
    if mode == "crc64" {
        request = request.checksum_algorithm(ChecksumAlgorithm::Crc64Nvme);
    }
    let upload = request.send().await.map_err(|err| anyhow::anyhow!("{err:?}"));
    if upload.is_ok() {
        println!("PASS upload file-backed ByteStream");
    }
    let mut download = client.get_object().bucket(&bucket).key(&key);
    if mode == "crc64" {
        download = download.checksum_mode(aws_sdk_s3::types::ChecksumMode::Enabled);
    }
    let downloaded = if upload.is_ok() {
        let object = download.send().await?;
        let chunks = stream::unfold(object.body, |mut body| async move {
            body.next().await.map(|result| (result.map_err(io_error), body))
        });
        verify(chunks).await
    } else {
        println!("SKIP download after upload failure");
        Ok(())
    };
    client.delete_object().bucket(&bucket).key(&key).send().await?;
    let error = client.head_object().bucket(&bucket).key(&key).send().await.unwrap_err();
    ensure!(error.as_service_error().is_some_and(|error| error.is_not_found()), "{error:?}");
    println!("PASS delete and HEAD 404 (absent after delete)");
    client.delete_object().bucket(&bucket).key(format!("{key}-never-created")).send().await?;
    println!("PASS delete missing key");
    upload?;
    downloaded
}
