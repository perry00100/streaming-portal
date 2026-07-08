const { Bubblewrap } = require('@bubblewrap/cli');
const path = require('path');

async function main() {
  const manifestPath = path.join(__dirname, 'twa-manifest.json');
  const app = new Bubblewrap(manifestPath);
  
  try {
    console.log('Starting Bubblewrap build...');
    await app.init();
    console.log('Building APK...');
    await app.build();
    console.log('APK built successfully!');
  } catch (err) {
    console.error('Error:', err.message);
  }
}

main();
