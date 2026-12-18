'use strict';
import { Dialog, Tasks, URP } from 'runtime';

if (!data.has_credentials) {
    const res = await Dialog.show({
        title: 'Remote Desktop Credentials',
        fields: [
            { name: 'user', label: 'Username', type: 'string', value: data.user || '' },
            { name: 'password', label: 'Password', type: 'password', value: '' },
        ],
        buttons: [
            { name: 'cancel', label: 'Cancel' },
            { name: 'connect', label: 'Connect', primary: true },
        ],
    });
    if (res.pushed !== 'connect') {
        throw new Error('Connection cancelled by user');
    }
    data.user = res.values.user;
    data.password = res.values.password;
}

// Let the launcher assign the local TCP/UDP relay port. The tunnel server
// learns the agent's remote port from the ticket; the two need not match.
const tunnel = await Tasks.startTunnel({
    addr: data.tunnel.host,
    port: data.tunnel.port,
    ticket: data.tunnel.ticket,
    startup_time_ms: data.tunnel.startup_time,
    check_certificate: data.tunnel.verify_ssl,
    shared_secret: data.shared_secret,
    use_udp: true,
});

data.port = tunnel.port;
data.udp_port = tunnel.udp_port;
data.server = '127.0.0.1';

URP.start(data);
