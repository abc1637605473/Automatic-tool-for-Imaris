function Invoke-ToolLoopback {
    param(
        [int]$Port,
        [ValidateSet('state', 'shutdown')][string]$Route = 'state',
        [int]$TimeoutSec = 2
    )
    if ($Port -lt 1 -or $Port -gt 65535) { throw 'Invalid loopback port.' }
    $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/api/$Route")
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.Timeout = $TimeoutSec * 1000
    $request.ReadWriteTimeout = $TimeoutSec * 1000
    if ($Route -eq 'shutdown') {
        $request.Method = 'POST'
        $request.ContentType = 'application/json'
        $body = [Text.Encoding]::UTF8.GetBytes('{}')
        $request.ContentLength = $body.Length
        $stream = $request.GetRequestStream()
        try { $stream.Write($body, 0, $body.Length) } finally { $stream.Dispose() }
    }
    $response = $request.GetResponse()
    try {
        if ([int]$response.StatusCode -ne 200) { throw 'Unexpected loopback response.' }
        $reader = [IO.StreamReader]::new($response.GetResponseStream(), [Text.Encoding]::UTF8)
        try { return $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
    } finally { $response.Dispose() }
}
