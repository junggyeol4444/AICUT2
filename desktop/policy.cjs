const path = require('node:path');

function validateRequest(route, options = {}) {
  if (typeof route !== 'string' || !/^\/[a-zA-Z0-9/_?=&%.+-]+$/.test(route)
      || route.includes('..') || route.startsWith('//')) throw new Error('Invalid API path');
  const method = options.method || 'GET';
  if (!['GET', 'POST'].includes(method)) throw new Error('Unsupported API method');
  if (options.body !== undefined && (typeof options.body !== 'string' || Buffer.byteLength(options.body) > 1024 * 1024)) {
    throw new Error('Invalid request body');
  }
  return { method, body: options.body };
}

function userPaths(root) {
  return Object.fromEntries(['projects', 'models', 'outputs', 'artifacts', 'logs', 'backups', 'temp']
    .map(name => [name, path.join(root, name)]));
}
module.exports = { validateRequest, userPaths };
