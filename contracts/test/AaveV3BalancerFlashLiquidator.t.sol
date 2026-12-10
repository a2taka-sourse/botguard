// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {AaveV3BalancerFlashLiquidator, IERC20} from "../src/AaveV3BalancerFlashLiquidator.sol";

interface Vm {
    function createSelectFork(string calldata urlOrAlias) external returns (uint256);
    function prank(address msgSender) external;
    function startPrank(address msgSender) external;
    function stopPrank() external;
    function deal(address who, uint256 newBalance) external;
    function expectRevert(bytes4 revertData) external;
    function expectRevert() external;
    function mockCall(address callee, bytes calldata data, bytes calldata returnData) external;
    function clearMockedCalls() external;
}

interface IWETH {
    function deposit() external payable;
    function approve(address spender, uint256 amount) external returns (bool);
}

interface IAavePoolFull {
    function ADDRESSES_PROVIDER() external view returns (address);
    function supply(address asset, uint256 amount, address onBehalfOf, uint16 referralCode) external;
    function borrow(address asset, uint256 amount, uint256 interestRateMode, uint16 referralCode, address onBehalfOf) external;
    function getUserAccountData(address user) external view returns (uint256, uint256, uint256, uint256, uint256, uint256);
}

interface IAddressesProvider {
    function getPriceOracle() external view returns (address);
}

interface IAaveOracle {
    function getAssetPrice(address asset) external view returns (uint256);
}

contract AaveV3BalancerFlashLiquidatorTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    // Arbitrum One Mainnet Addresses
    address constant BALANCER_VAULT = 0xBA12222222228d8Ba445958a75a0704d566BF2C8;
    address constant AAVE_POOL      = 0x794a61358D6845594F94dc1DB02A252b5b4814aD;
    address constant UNIV3_ROUTER   = 0xE592427A0AEce92De3Edee1F18E0157C05861564;

    address constant WBTC   = 0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f;
    address constant WETH   = 0x82aF49447D8a07e3bd95BD0d56f35241523fBab1;
    address constant WSTETH = 0x5979D7b546E38E414F7E9822514be443A4800529;
    address constant USDC   = 0xaf88d065e77c8cC2239327C5EDb3A432268e5831;
    address constant USDT   = 0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9;
    address constant LUSD   = 0x93b346b6BC2548dA6A1E7d98E9a421B42541425b;

    address constant COLD_VAULT   = 0xc01d000000000000000000000000000000000001;
    address constant HOT_EXEC     = 0xe0eC000000000000000000000000000000000002;
    address constant ATTACKER     = 0xbad0000000000000000000000000000000000003;
    address constant TEST_BORROWER = 0x7bCF8D4BD99e8250C3197127CA04ec7FeF62f19d;

    function _deploy() internal returns (AaveV3BalancerFlashLiquidator) {
        address[] memory cols = new address[](3);
        cols[0] = WBTC;
        cols[1] = WETH;
        cols[2] = WSTETH;

        address[] memory debts = new address[](3);
        debts[0] = USDC;
        debts[1] = USDT;
        debts[2] = WETH;

        return new AaveV3BalancerFlashLiquidator(
            BALANCER_VAULT,
            AAVE_POOL,
            UNIV3_ROUTER,
            COLD_VAULT,
            HOT_EXEC,
            cols,
            debts
        );
    }

    function test_StrictRoleSeparation() public {
        AaveV3BalancerFlashLiquidator liq = _deploy();

        vm.prank(HOT_EXEC);
        vm.expectRevert(AaveV3BalancerFlashLiquidator.OnlyOwner.selector);
        liq.setPaused(true);

        vm.prank(HOT_EXEC);
        vm.expectRevert(AaveV3BalancerFlashLiquidator.OnlyOwner.selector);
        liq.setExecutor(ATTACKER);

        vm.prank(HOT_EXEC);
        vm.expectRevert(AaveV3BalancerFlashLiquidator.OnlyOwner.selector);
        liq.sweepStrayToVault(USDC);

        AaveV3BalancerFlashLiquidator.LiquidationParams memory p = AaveV3BalancerFlashLiquidator.LiquidationParams({
            collateralAsset: WETH,
            debtAsset: USDC,
            borrower: TEST_BORROWER,
            debtToCover: 100e6,
            minProfit: 1e6,
            deadline: block.timestamp + 60,
            directFee: 500,
            swapPath: "",
            intentHash: bytes32(uint256(1))
        });

        vm.prank(ATTACKER);
        vm.expectRevert(AaveV3BalancerFlashLiquidator.OnlyExecutor.selector);
        liq.executeLiquidation(p);

        address[] memory t = new address[](1);
        uint256[] memory a = new uint256[](1);
        uint256[] memory f = new uint256[](1);
        vm.prank(ATTACKER);
        vm.expectRevert(AaveV3BalancerFlashLiquidator.OnlyBalancerVault.selector);
        liq.receiveFlashLoan(t, a, f, "");
    }

    function test_AssetAllowlistBlocksLUSDTrap() public {
        AaveV3BalancerFlashLiquidator liq = _deploy();

        AaveV3BalancerFlashLiquidator.LiquidationParams memory p = AaveV3BalancerFlashLiquidator.LiquidationParams({
            collateralAsset: WETH,
            debtAsset: LUSD,
            borrower: TEST_BORROWER,
            debtToCover: 200e18,
            minProfit: 1e18,
            deadline: block.timestamp + 60,
            directFee: 3000,
            swapPath: "",
            intentHash: bytes32(uint256(2))
        });

        vm.prank(HOT_EXEC);
        vm.expectRevert(AaveV3BalancerFlashLiquidator.AssetNotAllowed.selector);
        liq.executeLiquidation(p);
    }

    function test_PreRevertGuardSavesGasOnHealthyPosition() public {
        vm.createSelectFork("https://arb1.arbitrum.io/rpc");
        AaveV3BalancerFlashLiquidator liq = _deploy();

        AaveV3BalancerFlashLiquidator.LiquidationParams memory p = AaveV3BalancerFlashLiquidator.LiquidationParams({
            collateralAsset: WETH,
            debtAsset: USDC,
            borrower: TEST_BORROWER,
            debtToCover: 500e6,
            minProfit: 10e6,
            deadline: block.timestamp + 60,
            directFee: 500,
            swapPath: "",
            intentHash: bytes32(uint256(3))
        });

        uint256 g0 = gasleft();
        vm.prank(HOT_EXEC);
        vm.expectRevert(); // PositionHealthy(hf)
        liq.executeLiquidation(p);
        uint256 used = g0 - gasleft();
        require(used < 150_000, "pre-revert guard used too much gas");
    }

    function test_RealArbitrumFork_0PctFlashloanLiquidation() public {
        vm.createSelectFork("https://arb1.arbitrum.io/rpc");
        AaveV3BalancerFlashLiquidator liq = _deploy();

        // 1. Create a real live WETH/USDC borrow position on the Arbitrum mainnet Aave v3 fork
        address borrower = address(0xb044000000000000000000000000000000000099);
        vm.deal(borrower, 4 ether);
        vm.startPrank(borrower);
        IWETH(WETH).deposit{value: 3 ether}();
        IWETH(WETH).approve(AAVE_POOL, 3 ether);
        IAavePoolFull(AAVE_POOL).supply(WETH, 3 ether, borrower, 0);
        // Borrow ~72% LTV in USDC (~1,050 USDC at ~$1,480 ETH)
        IAavePoolFull(AAVE_POOL).borrow(USDC, 3_150e6, 2, 0, borrower);
        vm.stopPrank();

        // 2. Simulate a sharp -15% ETH oracle drop so HF drops below 1.00
        address provider = IAavePoolFull(AAVE_POOL).ADDRESSES_PROVIDER();
        address oracle = IAddressesProvider(provider).getPriceOracle();
        uint256 liveEthPrice = IAaveOracle(oracle).getAssetPrice(WETH);
        uint256 droppedPrice = (liveEthPrice * 80) / 100;
        vm.mockCall(
            oracle,
            abi.encodeWithSelector(IAaveOracle.getAssetPrice.selector, WETH),
            abi.encode(droppedPrice)
        );

        (, , , , , uint256 hfAfterDrop) = IAavePoolFull(AAVE_POOL).getUserAccountData(borrower);
        require(hfAfterDrop < 1e18, "borrower must be liquidatable after -15% drop");

        // 3. Execute real 0% Balancer V2 flashloan -> Aave v3 liquidationCall -> Uniswap V3 0.05% swap -> COLD_VAULT
        uint256 vaultBefore = IERC20(USDC).balanceOf(COLD_VAULT);
        require(vaultBefore == 0, "vault must start at 0");

        AaveV3BalancerFlashLiquidator.LiquidationParams memory p = AaveV3BalancerFlashLiquidator.LiquidationParams({
            collateralAsset: WETH,
            debtAsset: USDC,
            borrower: borrower,
            debtToCover: 1_575e6, // 50% debt, zero dust on collateral & debt
            minProfit: 20e6,    // Require >= $20 USDC profit or revert atomically
            deadline: block.timestamp + 60,
            directFee: 500,     // Real Uniswap V3 WETH/USDC 0.05% pool on Arbitrum
            swapPath: "",
            intentHash: keccak256("botguard-phase4-arbitrum-fork-e2e")
        });

        vm.prank(HOT_EXEC);
        liq.executeLiquidation(p);

        uint256 vaultAfter = IERC20(USDC).balanceOf(COLD_VAULT);
        uint256 contractLeftover = IERC20(USDC).balanceOf(address(liq));

        vm.clearMockedCalls();

        require(contractLeftover == 0, "contract must retain zero idle tokens");
        require(vaultAfter > 20e6, "expected > $20 USDC profit swept to COLD_VAULT");
    }
}

