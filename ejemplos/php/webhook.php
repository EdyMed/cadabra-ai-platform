<?php
// Bot mínimo en PHP (7.4+ con curl): recibe los mensajes de Cadabra, verifica la firma y responde por la API.
// Sube este archivo a tu hosting (https) y usa su URL como webhook. Define las variables de entorno
// CADABRA_API_KEY y CADABRA_SECRETO (o reemplázalas abajo).
$API = 'https://plataforma.appcadabra.cl';
$apiKey = getenv('CADABRA_API_KEY');
$secreto = getenv('CADABRA_SECRETO');

$cuerpo = file_get_contents('php://input');
$timestamp = $_SERVER['HTTP_X_CADABRA_TIMESTAMP'] ?? '';
$firma = $_SERVER['HTTP_X_CADABRA_FIRMA'] ?? '';
$esperada = 'sha256=' . hash_hmac('sha256', $timestamp . '.' . $cuerpo, $secreto);

if (!$timestamp || abs(time() - (int)$timestamp) > 300 || !hash_equals($esperada, $firma)) {
    http_response_code(401);
    exit;
}

$evento = json_decode($cuerpo, true);
if ($evento['evento'] === 'mensaje.recibido' && empty($evento['prueba'])) {
    $ch = curl_init("$API/v1/messages");
    curl_setopt_array($ch, [
        CURLOPT_POST => true,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_TIMEOUT => 15,
        CURLOPT_HTTPHEADER => ["Authorization: Bearer $apiKey", 'Content-Type: application/json'],
        CURLOPT_POSTFIELDS => json_encode([
            'linea' => $evento['linea']['phone_number_id'],
            'para' => $evento['contacto']['telefono'],
            'tipo' => 'texto',
            'texto' => 'Recibí tu mensaje: ' . $evento['mensaje']['texto'],
        ]),
    ]);
    curl_exec($ch);
    curl_close($ch);
}
http_response_code(200);
