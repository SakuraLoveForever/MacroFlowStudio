param([int]$Port)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -TypeDefinition @"
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class RiftLaunchSender {
    [StructLayout(LayoutKind.Sequential)]
    struct Buffer { public int length; public IntPtr bytes; }

    [DllImport("ws2_32.dll", SetLastError = true)]
    static extern int send(IntPtr socket, byte[] data, int length, int flags);

    [DllImport("ws2_32.dll", SetLastError = true)]
    static extern int WSASend(IntPtr socket, Buffer[] buffers, int count, ref int sent,
                              int flags, IntPtr overlapped, IntPtr completion);

    [DllImport("ws2_32.dll")]
    static extern void WSASetLastError(int error);

    public static void Check(IntPtr socket, byte[] data, bool scatter, int flags, int expectedError) {
        int sent;
        int error;
        if (scatter) {
            var pinned = GCHandle.Alloc(data, GCHandleType.Pinned);
            try {
                IntPtr start = pinned.AddrOfPinnedObject();
                var buffers = new Buffer[] {
                    new Buffer { length = 3, bytes = start },
                    new Buffer { length = data.Length - 3, bytes = IntPtr.Add(start, 3) }
                };
                sent = 0;
                WSASetLastError(123);
                if (WSASend(socket, buffers, buffers.Length, ref sent, flags, IntPtr.Zero, IntPtr.Zero) == -1)
                    sent = -1;
                error = Marshal.GetLastWin32Error();
            } finally { pinned.Free(); }
        } else {
            WSASetLastError(123);
            sent = send(socket, data, data.Length, flags);
            error = Marshal.GetLastWin32Error();
        }
        int expectedSent = expectedError == 10035 ? -1 : data.Length;
        if (sent != expectedSent || (expectedError >= 0 && error != expectedError))
            throw new Win32Exception(error, "Unexpected send receipt: " + sent + ", last error: " + error);
    }
}
"@

function Frame([string]$Name, [string]$Content) {
    $bytes = [Text.Encoding]::ASCII.GetBytes($Content)
    return ([BitConverter]::GetBytes(4 + $Name.Length + $bytes.Length) +
            [BitConverter]::GetBytes([uint16]$Name.Length) + [Text.Encoding]::ASCII.GetBytes($Name) +
            [BitConverter]::GetBytes([uint16]$bytes.Length) + $bytes)
}

$heartbeat = Frame 'airHeartBeat' ''
$launch = Frame 'startLauncher' '{"app":"battle","args":"fixture"}'
$client = [Net.Sockets.TcpClient]::new('127.0.0.1', $Port)
try {
    $handle = $client.Client.Handle
    $stream = $client.GetStream()
    [RiftLaunchSender]::Check($handle, $heartbeat, $false, 0, -1)
    while (($command = $stream.ReadByte()) -gt 0) {
        switch ($command) {
            2 { [RiftLaunchSender]::Check($handle, $launch, $false, 0, 123) }
            3 {
                [RiftLaunchSender]::Check($handle, $launch, $true, 0, 123)
                [RiftLaunchSender]::Check($handle, [byte[]](1, 2, 3), $false, 0, 10035)
                [RiftLaunchSender]::Check($handle, $launch, $true, 1, 10035)
            }
            4 { [RiftLaunchSender]::Check($handle, $launch, $false, 0, 123) }
            5 { [RiftLaunchSender]::Check($handle, $launch, $true, 0, -1) }
        }
        [RiftLaunchSender]::Check($handle, $heartbeat, $false, 0, -1)
    }
} finally { $client.Dispose() }
